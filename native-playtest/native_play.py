"""Play Spring Line in the visible VeriWorld release binary on Windows."""

import argparse
import asyncio
import hashlib
import importlib
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime
from functools import partial
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit

from playtest import LocalServer, fingerprint, timestamp
from native_release import default_source, default_binary, validate_source
from native_events import OperationLog, input_edges
from native_conversation import Conversation


HERE = Path(__file__).resolve().parent
ROOT = HERE


class VLMProtocolError(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate field in assistant action.")
    return fields


def preview_ports():
    """A new local playtest can run beside a game the player already has open."""
    for offset in range(100):
        with socket.socket() as api, socket.socket() as engine:
            try:
                api.bind(("127.0.0.1", 18784 + offset))
                engine.bind(("127.0.0.1", 19784 + offset))
            except OSError:
                continue
            return api.getsockname()[1], engine.getsockname()[1]
    raise OSError("No free local port pair for a new native playtest.")


def freeze(folder, task):
    output = folder / "interface"
    output.mkdir()
    paths = {HERE / f for f in ("native_play.py", "native_events.py", "native_inspector.py",
                                "native_conversation.py", "native_release.py", "playtest.py")}
    paths.update(task.interface_sources)
    hashes = {}
    for path in sorted(paths):
        content = path.read_bytes()
        (output / path.name).write_bytes(content)
        hashes[path.name] = hashlib.sha256(content).hexdigest()
    condition = {k: v for k, v in task.binding.items() if k != "seed"}
    return hashes, fingerprint({"binding": condition, "files": hashes,
                                "controls": task.controls_contract, "protocol": task.protocol})


class NativeRun:
    def __init__(self, args, task, folder):
        if args.mode in ("api", "computer_use") and not args.approved_run:
            raise ValueError("Benchmark runs require a confirmed native human playtest.")
        self.args, self.task, self.folder = args, task, folder
        self.root = folder
        self.engine = None
        self.lock = asyncio.Lock()
        self.phase = "starting"
        self.step = 0
        self.last_save = time.monotonic()
        folder.mkdir(parents=True, exist_ok=False)
        self.ops = OperationLog(folder.resolve(), args.mode, not args.no_inspector)
        self.active_operation = None
        files, profile = freeze(folder, task)
        approved_id = None
        if args.approved_run:
            prior = task.verify_approval_receipt(args.approved_run)
            review = prior.get("review") or {}
            if (prior.get("mode") != "human" or prior.get("status") != "completed"
                    or review.get("decision") != "confirmed" or review.get("profile") != profile
                    or prior.get("profile") != profile):
                raise ValueError("This native game and control version needs a confirmed native human playtest.")
            approved_id = prior["id"]
        self.data = {"format": "veriworld.native-playtest.v1", "id": uuid.uuid4().hex, "round": 1,
                     "mode": args.mode, "status": "starting", "created_at": timestamp(),
                     "task": task.name, "binding": task.binding, "profile": profile, "native_files": files,
                     "controls": task.controls_contract, "prompt": task.prompt, "approved_by_run": approved_id,
                     "operations": self.ops.path.name, "adapter": args.game, "inspector": not args.no_inspector,
                     "observation_protocol": "live_native_viewport",
                     "input": [], "actions": [], "observations": [], "verifier": None, "review": None}
        self.save()
        self.set_active_round()
        self.start_conversation()

    def start_conversation(self):
        model = getattr(self.args, "vlm_model", None)
        self.model_turns = bool(model and self.args.mode in ("api", "automation_test"))
        self.decision_phases = getattr(self.task, "vlm_decision_phases", ("ready",))
        self.trial_frames = []
        self.conversation = Conversation(self.folder, model=model, system=getattr(self.task, "vlm_system", None),
                                         request_options={"max_tokens": 128, "temperature": 0},
                                         video_type=getattr(self.task, "vlm_video_type", None))

    @property
    def round_dir(self):
        return self.folder.relative_to(self.root).as_posix()

    async def capture_for_model(self):
        try:
            frame, _ = await self.capture(for_model=True)
            return self.root / frame["file"]
        except (TimeoutError, OSError, RuntimeError) as exc:
            self.ops.write("diagnostic", "Model observation unavailable", "runtime", None, {"error": str(exc)})
            return None

    async def prepare_decision(self):
        builder = getattr(self.task, "vlm_turn", None)
        if builder is None or self.phase not in self.decision_phases or self.conversation.pending:
            return
        if self.phase == "ready" and getattr(self.task, "vlm_trial_steps", ()):
            images = self.trial_frames
            if len(images) != len(self.task.vlm_trial_steps):
                self.ops.write("diagnostic", "Incomplete trial observations", "runtime", None,
                               {"observed": len(images), "expected": len(self.task.vlm_trial_steps)})
                if self.model_turns:
                    self.mark_unscored("One or more required trial frames are unavailable.")
                return
        else:
            first = await self.capture_for_model()
            images = [first] if first else []
        kwargs = builder(self.phase, images)
        if kwargs is None:
            if self.model_turns:
                self.mark_unscored(f"The adapter did not produce a decision for phase {self.phase}.")
            return
        turn = self.conversation.begin(**kwargs, phase=self.phase, kind="model" if self.model_turns else "equivalent")
        self.ops.write("vlm_pending", f"Game {self.data['round']} · turn {turn['turn']}", "runtime", None, None,
                       vlm_ref=turn, round_dir=self.round_dir)
        self.save()

    def mark_unscored(self, reason):
        self.data.update(status="unscored", model_error=reason)
        self.save()

    def accepts_answer(self, action):
        validate = getattr(self.task, "accepts_answer", None)
        return validate(action) if validate else action in self.task.allowed_choices

    async def begin_trial(self, entry=None):
        await self.task.start_trial(self.engine)
        if entry is not None:
            self.data["actions"].append(entry)
        self.step = 0
        await self.phase_to("observing")
        if not self.conversation.pending:
            self.trial_frames = []
            if 0 in getattr(self.task, "vlm_trial_steps", ()):
                frame = await self.capture_for_model()
                if frame:
                    self.trial_frames.append(frame)

    async def begin_round(self, *, replay=False):
        if replay or ((self.model_turns or self.args.mode == "api") and getattr(self.task, "vlm_auto_trial", False)):
            self.data["trial_preparation"] = {"source": "replay" if replay else "harness", "phase": self.phase,
                                              "step": self.step, "at": timestamp()}
            await self.begin_trial()
            if not replay:
                self.state_event("Harness started the observation")
        else:
            await self.prepare_decision()

    def set_active_round(self):
        pointer = {"id": self.data["id"], "round": self.data["round"],
                   "receipt": (self.folder / "receipt.json").relative_to(self.root).as_posix()}
        tmp = self.root / "active-round.tmp"
        tmp.write_text(json.dumps(pointer, indent=2), encoding="utf-8")
        tmp.replace(self.root / "active-round.json")

    def save(self):
        self.data.update(phase=self.phase, step=self.step)
        tmp = self.folder / "receipt.tmp"
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        tmp.replace(self.folder / "receipt.json")
        self.last_save = time.monotonic()

    def view(self):
        out = {k: self.data[k] for k in ("id", "round", "task", "mode", "status")}
        if self.model_turns or self.args.mode == "api":
            if getattr(self.task, "question", None):
                out["prompt"] = self.task.question
        else:
            out.update(prompt=self.data["prompt"], controls=self.data["controls"])
        out.update(phase=self.phase, step=self.step, frame="/api/frame.png")
        out["choices_remaining"] = self.task.binding["action_budget"] - sum(
            self.accepts_answer(entry["action"]) for entry in self.data["actions"])
        if self.data["verifier"]:
            out["result"] = self.data["verifier"]
        if "model_error" in self.data:
            out["model_error"] = self.data["model_error"]
        return out

    async def phase_to(self, phase, text=""):
        self.phase = phase
        await self.task.set_phase(self.engine, phase, text, round_number=self.data["round"])
        self.save()

    async def capture(self, *, for_model=False):
        from release_engine import screenshot
        name = f"{'model' if for_model else 'view'}-{len(self.data['observations']):06d}.png"
        capture_frame = getattr(self.task, "capture_model_frame", screenshot) if for_model else screenshot
        path = await capture_frame(self.engine, self.folder / name)
        png = path.read_bytes()
        frame = {"file": path.name, "phase": self.phase, "step": self.step, "view": "model" if for_model else "player",
                 "sha256": hashlib.sha256(png).hexdigest()}
        self.data["observations"].append(frame)
        return {**frame, "file": path.relative_to(self.root).as_posix()}, png

    def state_event(self, label, kind="state"):
        self.ops.write(kind, label, "runtime", {"method": "GET", "path": "/api/session"},
                       {"status": 200, "body": self.view()}, equivalent=True, caused_by=self.active_operation)

    async def restart(self, entry):
        old = self.data
        next_id = uuid.uuid4().hex
        next_seed = old["binding"]["seed"] + 1
        folder = self.root / "rounds" / next_id
        folder.mkdir(parents=True)
        shutil.copytree(self.root / "interface", folder / "interface")
        await self.task.reset_engine(self.engine, next_seed, old["binding"]["variant"])
        await self.task.begin_input_round(self.engine)
        old["restart"] = {**entry, "prior_status": old["status"], "next_id": next_id, "next_seed": next_seed}
        if old["status"] != "completed":
            old["status"] = "restarted"
        self.save()
        self.folder = folder
        self.data = {k: old[k] for k in ("format", "mode", "task", "profile", "native_files", "controls",
                                         "prompt", "approved_by_run", "adapter", "inspector", "observation_protocol",
                                         "pid", "engine_port", "api_port", "window")}
        self.data.update(id=next_id, previous_id=old["id"], round=old["round"] + 1, created_at=timestamp(),
                         binding=dict(self.task.binding), status="running", input=[], actions=[], observations=[],
                         operations="../../operations.jsonl", verifier=None, review=None)
        self.step = 0
        self.phase = "idle"
        self.start_conversation()
        await self.begin_round(replay=True)
        self.set_active_round()

    async def apply(self, action, via, seq=None, *, model_ref=None):
        before, step = self.phase, self.step
        from_model = model_ref is not None
        round_dir = self.round_dir
        request = {"method": "POST", "path": "/api/action", "body": {"id": self.data["id"], "action": action}}
        raw = input_edges(self.data["input"], seq)
        if before in ("idle", "ready") and action == {"trial": "replay"}:
            phase, label = "observing", "Watch trial bounce"
        elif before in self.decision_phases and self.accepts_answer(action):
            phase, label = "scoring", "Submit game action"
        elif before in ("idle", "observing", "ready", "scoring", "review", "finished") and action == {"game": "restart"}:
            phase, label = "restart", "Replay · new round"
        else:
            raise ValueError("This action is unavailable in the current phase.")
        evidence = None
        if not from_model:
            try:
                evidence, _ = await self.capture()
            except (TimeoutError, OSError) as exc:
                self.ops.write("diagnostic", "Pre-action frame unavailable", "runtime", None,
                               {"error": str(exc), "phase": before, "step": step})
        entry = {"action": action, "phase": before, "step": step, "via": via, "at": timestamp()}
        if seq is not None:
            entry["event_seq"] = seq
            if phase == "restart" and raw and raw[-1]["phase"] != before:
                entry.update(phase_at_dispatch=before, step_at_dispatch=step,
                             phase=raw[-1]["phase"], step=raw[-1]["sim_step"])
        if phase == "restart":
            await self.restart(entry)
        elif phase == "observing":
            await self.begin_trial(entry)
        else:
            await self.task.fire(self.engine, action)
            self.data["actions"].append(entry)
            self.step = 0
            await self.phase_to(phase)
        if model_ref is None and phase == "scoring" and not self.model_turns and self.conversation.pending:
            model_ref = self.conversation.finish(self.conversation.pending, equivalent_action=action, actor=self.args.mode)
        response = {"accepted": True, "action": action, **self.view()}
        actor = "model" if from_model else via
        self.active_operation = self.ops.write("action", label, actor, request, {"status": 200, "body": response},
                                              raw=raw, observation=evidence, equivalent=from_model or via != "api")
        if model_ref:
            self.ops.write("vlm_response", f"Game {self.data['round']} · turn {model_ref['turn']}", actor,
                           None if from_model else request, {"status": 200, "body": response}, raw=raw, equivalent=via != "api",
                           caused_by=self.active_operation, vlm_ref=model_ref, round_dir=round_dir)
        if phase == "restart":
            self.state_event(f"Round {self.data['round']} · watching the bounce", "round")
        return response

    async def handle_inputs(self, batch):
        self.data["input"].extend({**e, "sim_step": self.step} for e in batch["events"])
        for command in batch["commands"]:
            if command["phase"] != self.phase and command["kind"] != "restart":
                continue
            kind, via, seq = command["kind"], command["via"], command["event_seq"]
            if (kind in ("action", "replay", "restart") and self.args.mode != "api"
                    and (not self.model_turns or kind == "restart")):
                if kind == "replay":
                    action = {"trial": "replay"}
                elif kind == "restart":
                    action = {"game": "restart"}
                else:
                    action = command["action"]
                await self.apply(action, via, seq)
                if kind == "restart":
                    break
            elif kind == "review" and self.phase == "review" and self.args.mode == "human":
                decision = command["decision"]
                if decision not in ("confirmed", "revise"):
                    continue
                self.data["review"] = {"decision": decision, "via": via, "event_seq": seq,
                                       "profile": self.data["profile"], "at": timestamp()}
                await self.phase_to("finished", "Controls confirmed." if decision == "confirmed" else "Changes requested.")
                self.ops.write("review", "Human control review", via, None, {"status": 200, "body": self.data["review"]},
                               raw=input_edges(self.data["input"], seq))

    async def tick(self):
        async with self.lock:
            batch = await self.task.poll_input(self.engine)
            await self.handle_inputs(batch)
            if self.phase in ("observing", "scoring") and self.data["status"] != "unscored":
                checkpoints = (getattr(self.task, "vlm_trial_steps", ())
                               if self.phase == "observing" and not self.conversation.pending else ())
                steps = min([self.task.steps_per_tick] + [s - self.step for s in checkpoints if s > self.step])
                state = await self.task.tick(self.engine, steps)
                self.step = state["step"]
                if self.step in checkpoints:
                    frame = await self.capture_for_model()
                    if frame:
                        self.trial_frames.append(frame)
                if state["phase"] == "choose":
                    await self.phase_to("ready")
                    self.state_event("Trial finished")
                    await self.prepare_decision()
                elif state["phase"] == "done":
                    v = state["verifier"]
                    self.data.update(status="completed", verifier=v, scored_at=timestamp())
                    await self.phase_to("review" if self.args.mode == "human" else "finished", self.task.result_label(v))
                    self.state_event("Native verifier result")
            if batch["events"] and time.monotonic() - self.last_save > 2:
                self.save()

    async def request(self, method, path, body):
        # Engine RPC and fixed-step changes share one serialized game thread.
        async with self.lock:
            if method == "GET" and path == "/api/vlm/request":
                if not self.conversation.pending:
                    raise VLMProtocolError(409, "No pending VLM request.")
                turn = self.conversation.pending
                payload = {"id": self.data["id"], "turn": turn["turn"], "dispatchable": self.model_turns,
                           "request": self.conversation.resolve(turn)}
                return "application/json", json.dumps(payload, allow_nan=False).encode()
            if method == "POST" and path == "/api/vlm/response":
                response = await self.model_response(body)
                return "application/json", json.dumps(response, allow_nan=False).encode()
            if method == "GET" and path == "/api/session":
                return "application/json", json.dumps(self.view()).encode()
            if method == "GET" and path == "/api/frame.png" and self.phase != "starting":
                frame, png = await self.capture(for_model=self.model_turns or self.args.mode == "api")
                self.save()
                self.ops.write("observation", "Read live viewport", "api", {"method": "GET", "path": path},
                               {"status": 200, "content_type": "image/png", "bytes": len(png),
                                "sha256": frame["sha256"]}, observation=frame)
                return "image/png", png
            if method == "POST" and path == "/api/action":
                try:
                    if self.model_turns:
                        raise ValueError("This run accepts decisions through /api/vlm/response.")
                    if self.args.mode not in ("api", "automation_test"):
                        raise ValueError("This run receives gameplay controls through its native game window.")
                    if self.args.mode == "api" and body.get("action") in ({"game": "restart"}, {"trial": "replay"}):
                        raise ValueError("This is a player control. Submit the task answer when the observation is ready.")
                    if body.get("id") != self.data["id"]:
                        raise ValueError("Wrong native session.")
                    response = await self.apply(body.get("action"), "api")
                except ValueError as exc:
                    self.ops.write("action", "Rejected API action", "api", {"method": method, "path": path, "body": body},
                                   {"status": 400, "body": {"error": str(exc)}})
                    raise
                return "application/json", json.dumps(response).encode()
            raise ValueError("Unknown native operation or the game is still starting.")

    async def model_response(self, body):
        turn = self.conversation.pending
        if not (self.model_turns and self.phase in self.decision_phases and turn and body.get("id") == self.data["id"]
                and type(body.get("turn")) is int and body["turn"] == turn["turn"]):
            raise VLMProtocolError(409, "No matching model turn is awaiting this response.")
        if "response" not in body:
            raise VLMProtocolError(400, "Missing provider response.")
        raw = body["response"]
        ref = self.conversation.finish(turn, raw_response=raw, actor="model")
        try:
            if not isinstance(raw, dict) or raw.get("model") != self.args.vlm_model:
                raise ValueError("Unexpected returned model identity.")
            choices = raw.get("choices") or []
            if not choices or not isinstance(choices[0], dict):
                raise ValueError("The response contains no model choice.")
            message = choices[0].get("message")
            if not isinstance(message, dict) or message.get("role") != "assistant":
                raise ValueError("Missing assistant message.")
            if (choices[0].get("finish_reason") != "stop" or message.get("refusal")
                    or message.get("tool_calls") or message.get("function_call")):
                raise ValueError("The response did not finish with a game action.")
            content = message["content"]
            if isinstance(content, list) and all(isinstance(p, dict) and p.get("type") == "text"
                                                  and isinstance(p.get("text"), str) for p in content):
                content = "".join(p["text"] for p in content)
            action = json.loads(content, object_pairs_hook=unique_fields)
            if action in ({"trial": "replay"}, {"game": "restart"}) or not self.accepts_answer(action):
                raise ValueError("Assistant response is outside the task answer contract.")
        except (KeyError, TypeError, ValueError, RecursionError) as exc:
            self.mark_unscored(str(exc))
            self.ops.write("vlm_response", "Model reply · unscored", "model", None,
                           {"status": 422, "body": {"accepted": False, "error": str(exc)}},
                           vlm_ref=ref, round_dir=self.round_dir)
            raise VLMProtocolError(422, str(exc)) from exc
        try:
            return await self.apply(action, "api", model_ref=ref)
        except (OSError, TimeoutError, ValueError, RuntimeError) as exc:
            reason = f"The engine could not apply the model action ({type(exc).__name__})."
            self.mark_unscored(reason)
            self.ops.write("vlm_response", "Model reply · engine error", "model", None,
                           {"status": 503, "body": {"accepted": False, "error": reason}},
                           vlm_ref=ref, round_dir=self.round_dir)
            raise VLMProtocolError(503, reason) from exc


class NativeAPI(BaseHTTPRequestHandler):
    def __init__(self, *args, game, loop, **kwargs):
        self.game, self.loop = game, loop
        super().__init__(*args, **kwargs)

    def respond(self, code, mime, content):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def dispatch(self):
        path = urlsplit(self.path).path
        if path == "/" and self.command == "GET":
            text = f"Play in the VeriWorld - {self.game.task.name} Unreal window. The API Inspector shows each operation."
            self.respond(200, "text/plain; charset=utf-8", text.encode())
            return
        try:
            body = {}
            if self.command == "POST":
                if self.headers.get("Origin") or self.headers.get_content_type() != "application/json":
                    raise ValueError("Use the local model API with application/json.")
                size = int(self.headers.get("Content-Length", 0))
                size_limit = 8 * 1024 * 1024 if path == "/api/vlm/response" else 16384
                if not 0 < size <= size_limit:
                    raise ValueError("Invalid request size.")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError("Expected a JSON object.")
            future = asyncio.run_coroutine_threadsafe(self.game.request(self.command, path, body), self.loop)
            mime, content = future.result(timeout=25)
            self.respond(200, mime, content)
        except (ValueError, TypeError, TimeoutError, RuntimeError, OSError) as exc:
            self.respond(getattr(exc, "status", 400), "application/json",
                         json.dumps({"accepted": False, "error": str(exc)}).encode())

    do_GET = do_POST = dispatch


async def run(args):
    folder = (args.output or ROOT / "runs" / "native_playtest" / (
        args.mode + "-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:5])).resolve()
    module_name, class_name = args.game.split(":")
    task_class = getattr(importlib.import_module(module_name), class_name)
    task = task_class(args.source, args.binary, args.seed, args.variant, args.engine_port, folder)
    game = NativeRun(args, task, folder)
    sys.path.insert(0, str(args.source.resolve()))
    from veriworld.infra.interactive.engine import InteractiveEngine
    from release_engine import execute

    with tempfile.TemporaryDirectory(prefix="veriworld-native-spring-") as work:
        width, height = task.binding.get("resolution", (960, 540))
        engine = InteractiveEngine(args.binary, args.engine_port, width=width, height=height, extra_args=[
            "-WebSocketAddress=127.0.0.1", "-NoCrashDialog", "-NoLogWindow", "-unattended",
            "-UserDir=" + work])
        game.engine = engine
        handler = partial(NativeAPI, game=game, loop=asyncio.get_running_loop())
        with LocalServer(("127.0.0.1", args.port), handler) as api:
            threading.Thread(target=api.serve_forever, daemon=True).start()
            game.data["api_port"] = api.server_port
            print(f"Native receipt: {folder / 'receipt.json'}   API: 127.0.0.1:{api.server_port}", flush=True)
            try:
                await engine.start(connect_timeout=100, warmup_seconds=12)
                game.data.update(pid=engine._proc.pid, engine_port=args.engine_port)
                target_level = getattr(task, "level", "Untitled")
                await engine.switch_level(target_level)
                for _ in range(35):
                    level = await execute(engine, "import unreal_runtime as ur\nprint('NW_LEVEL ' + ur.Engine.GameplayStatics.GetCurrentLevelName(True))")
                    if any(line.partition("NW_LEVEL ")[2].strip() == target_level for line in level.splitlines()):
                        break
                    await asyncio.sleep(.3)
                else:
                    raise RuntimeError("The release did not load the interactive level.")
                await task.prepare_engine(engine)
                title = f"VeriWorld - {task.name}" + (" (QA)" if args.mode == "automation_test" else "")
                window = await task.install_input(engine, title=title)
                game.data["window"] = window
                game.data.update(status="running")
                await game.phase_to("idle")
                game.ops.open(window["hwnd"])
                game.state_event("Round 1 ready", "round")
                async with game.lock:
                    await game.begin_round()
                print("Live Unreal window ready. Space watches the trial; Replay starts a new round.", flush=True)
                while engine._proc.poll() is None:
                    started = time.monotonic()
                    await game.tick()
                    delay = task.steps_per_tick / task.rate_hz if game.phase in ("observing", "scoring") else .10
                    await asyncio.sleep(max(.002, delay - (time.monotonic() - started)))
            except (KeyboardInterrupt, asyncio.CancelledError):
                pass
            except Exception as exc:
                if engine._proc is None or engine._proc.poll() is None:
                    game.data["error"] = str(exc)
                    raise
            finally:
                if game.data["status"] not in ("completed", "unscored"):
                    game.data["status"] = "interrupted"
                if engine._proc is not None:
                    game.data["engine_exit_code"] = engine._proc.poll()
                game.save()
                game.ops.close()
                if engine._proc is not None and engine._proc.poll() is None:
                    try:
                        await task.close_input(engine)
                    except Exception:
                        pass
                await engine.stop()
                api.shutdown()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path, default=default_source(), help="Pinned VeriWorld source checkout")
    p.add_argument("--binary", type=Path, default=default_binary(), help="Windows F Shipping executable")
    p.add_argument("--mode", choices=("human", "api", "computer_use", "automation_test"), default="human")
    p.add_argument("--game", default="native_spring:SpringLineTask", help="Trusted local native game adapter, module:Class")
    p.add_argument("--no-inspector", action="store_true", help="Record the operation log without opening its desktop window")
    p.add_argument("--vlm-model", help="Exact Chat Completions model ID for a model-driven API or test run")
    p.add_argument("--approved-run", type=Path)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--variant", default="base", help="Fixture variant supported by the selected game")
    p.add_argument("--engine-port", type=int)
    p.add_argument("--port", type=int, help="Local model API")
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    try:
        validate_source(args.source)
    except (OSError, ValueError) as exc:
        p.error(str(exc))
    if not args.binary or not args.binary.is_file():
        p.error("Extract release F, then set VERIWORLD_BINARY or pass --binary. See README.md.")
    if args.mode == "human" and args.port is None and args.engine_port is None:
        args.port, args.engine_port = preview_ports()
    else:
        args.port = 18784 if args.port is None else args.port
        args.engine_port = 19784 if args.engine_port is None else args.engine_port
    if args.mode in ("api", "computer_use") and not args.approved_run:
        p.error("Use --approved-run with a human-confirmed native playtest receipt.")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
