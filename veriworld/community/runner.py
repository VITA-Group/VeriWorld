"""Run a reviewed community task on a fresh release runtime and record its decisions."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib.util
import io
import json
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
import sys
import tempfile
import uuid

from PIL import Image

from veriworld.common.cli import select_config
from veriworld.common.vlm import VLMClient, load_configs
from veriworld.infra.interactive.engine import InteractiveEngine

from .catalog import parse_json


def _json(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)


def _observation_png(path):
    data = path.read_bytes()
    with Image.open(io.BytesIO(data)) as image:
        if image.format not in {"PNG", "JPEG", "WEBP"} or getattr(image, "n_frames", 1) != 1:
            raise ValueError("Each observation must be a single PNG, JPEG, or WebP frame")
        if image.format == "PNG":
            image.verify()
            return data
        # The release's Anthropic adapter understands PNG data URLs. Capture
        # the same normalized pixels for every provider and for scripted tests.
        normalized = io.BytesIO()
        mode = "RGBA" if "A" in image.getbands() else "RGB"
        image.convert(mode).save(normalized, format="PNG")
        return normalized.getvalue()


@contextmanager
def _task_module(spec):
    # Treat the unit as a package so that task.py may use relative helper imports.
    name = "_vw_community_" + uuid.uuid4().hex
    entry = importlib.util.spec_from_file_location(
        name, spec.directory / "task.py", submodule_search_locations=[str(spec.directory)]
    )
    module = importlib.util.module_from_spec(entry)
    sys.modules[name] = module
    try:
        entry.loader.exec_module(module)
        if not asyncio.iscoroutinefunction(getattr(module, "run", None)):
            raise ValueError("task.py must define async def run(episode)")
        yield module
    finally:
        for key in list(sys.modules):
            if key == name or key.startswith(name + "."):
                del sys.modules[key]


@asynccontextmanager
async def _runtime(build, port):
    with tempfile.TemporaryDirectory(prefix="veriworld-community-") as work:
        engine = InteractiveEngine(Path(build), port, width=960, height=540, extra_args=[
            "-RenderOffscreen", "-unattended", "-NoCrashDialog", "-NoLogWindow", "-UserDir=" + work,
        ])
        try:
            await engine.start(connect_timeout=120, warmup_seconds=16)
            await engine.switch_level("Untitled")
            marker = "VW_COMMUNITY_LEVEL "
            for _ in range(30):
                reply = await engine.python_exec(
                    "import unreal_runtime as ur\nprint('VW_COMMUNITY_LEVEL ' + "
                    "ur.Engine.GameplayStatics.GetCurrentLevelName(True))"
                )
                if marker + "Untitled" in str(reply):
                    break
                await asyncio.sleep(.5)
            else:
                raise RuntimeError("Unreal did not load the initial level Untitled")
            yield engine
        finally:
            await engine.stop()


class Episode:
    def __init__(self, engine, seed, output, receipt, save, actions, config):
        self.engine = engine
        self.seed = seed
        self.output = output
        self._receipt = receipt
        self._save = save
        self._actions = actions
        self._messages = []
        self._expected_model = None
        self._client = None
        if config is not None:
            self._client = VLMClient.from_config(config, max_retries=1)
            self._expected_model = config.client_options.get("expected_model") or config.model
            self._receipt["requested_model"] = config.client_options.get("request_model") or config.model

    def set_system_prompt(self, text):
        """Set the instructions shared by every decision before the first turn."""
        if self._receipt["turns"]:
            raise ValueError("Set the system prompt before the first decision")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("The system prompt must be nonempty text")
        self._receipt["system_prompt"] = text
        self._messages = [{"role": "system", "content": text}]
        self._save()

    async def ask(self, prompt=None, images=()):
        """Present text, ordered images, or both and return one JSON action."""
        if prompt is not None and not isinstance(prompt, str):
            raise ValueError("The decision prompt must be text")
        if prompt is not None and not prompt.strip():
            prompt = None
        if isinstance(images, (str, bytes, Path)):
            raise ValueError("images must be a sequence of paths inside the episode output")
        turns = self._receipt["turns"]
        index = len(turns)
        turn = {"prompt": prompt, "images": []}
        turns.append(turn)
        parts = [{"type": "text", "text": prompt}] if prompt is not None else []
        folder = self.output / "turns" / f"{index + 1:03d}"
        folder.mkdir(parents=True)
        for i, image in enumerate(images, 1):
            path = (self.output / image).resolve()
            if not path.is_relative_to(self.output):
                raise ValueError("Observation images must be inside the episode output")
            data = _observation_png(path)
            link = folder / f"image-{i:03d}.png"
            link.write_bytes(data)
            turn["images"].append({"path": link.relative_to(self.output).as_posix(),
                                   "sha256": hashlib.sha256(data).hexdigest()})
            if self._client is not None:
                url = "data:image/png;base64," + base64.b64encode(data).decode("ascii")
                parts.append({"type": "image_url", "image_url": {"url": url}})
        if prompt is None and not turn["images"]:
            raise ValueError("A decision requires text or at least one observation image")
        self._save()
        if self._client is None:
            if index >= len(self._actions):
                raise ValueError(f"Missing scripted action for decision {index + 1}")
            action = json.loads(_json(self._actions[index]))
        else:
            self._messages.append({"role": "user", "content": parts})
            client = self._client
            try:
                reply = await asyncio.to_thread(client.chat, self._messages, temperature=0)
            except Exception as exc:
                # Provider diagnostics can include request URLs, authentication or headers.
                raise ValueError(f"Model request failed ({type(exc).__name__})") from None
            if isinstance(reply, list) and all(
                isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
                for part in reply
            ):
                reply = "".join(part["text"] for part in reply)
            if not isinstance(reply, str):
                raise ValueError("Model response did not contain text")
            if any(key and key in reply for key in client.api_keys):
                raise ValueError("Provider echoed a configured credential")
            turn.update(reply=reply, returned_model=client.last_returned_model,
                        finish_reason=client.last_raw_finish_reason)
            if client.last_returned_model != self._expected_model:
                raise ValueError("Unexpected model identity")
            if str(client.last_raw_finish_reason).lower() not in {
                "stop", "end_turn", "stop_sequence", "finishreason.stop", "finish_reason_stop"
            }:
                raise ValueError("Incomplete model response")
            raw = client.last_response or {}
            for choice in (raw.get("choices") or [])[:1]:
                msg = choice.get("message") or {}
                if msg.get("refusal") or msg.get("tool_calls") or msg.get("function_call"):
                    raise ValueError("Model returned a refusal or tool call")
            if any(p.get("type") == "refusal" for p in (raw.get("content") or []) if isinstance(p, dict)):
                raise ValueError("Model returned a refusal")
            action = parse_json(reply)
            self._messages.append({"role": "assistant", "content": reply})
        if not isinstance(action, dict):
            raise ValueError("Task answers must be JSON objects")
        turn["action"] = json.loads(_json(action))
        self._save()
        return action


async def run_episode(spec, *, seed, build, output, port, actions=None, model=None, configs=None):
    """Run one contributed task. Existing output directories are never reused."""
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    receipt = {
        "format": "veriworld.community.episode.v1", "task": spec.id, "version": spec.version,
        "seed": seed, "controller": "scripted" if actions is not None else "vlm",
        "outcome": "UNSCORED", "passed": None, "turns": [], "evidence": {},
    }
    if model is not None:
        receipt["model_config"] = model

    def save():
        path = output / "receipt.tmp"
        path.write_text(_json(receipt) + "\n", encoding="utf-8")
        path.replace(output / "receipt.json")

    save()
    try:
        if type(seed) is not int or seed not in spec.seeds:
            raise ValueError("Seed is not declared in this task's manifest")
        if (actions is None) == (model is None):
            raise ValueError("Select exactly one controller: actions or model")
        if actions is not None and (not isinstance(actions, (list, tuple))
                                    or any(not isinstance(a, dict) for a in actions)):
            raise ValueError("Scripted actions must be a sequence of JSON objects")
        config = select_config(load_configs(configs), model) if model is not None else None
        with _task_module(spec) as task:
            async with _runtime(build, port) as engine:
                episode = Episode(engine, seed, output, receipt, save, actions, config)
                result = await task.run(episode)
        turns = receipt["turns"]
        if not turns or any("action" not in turn for turn in turns):
            raise ValueError("Task must complete at least one decision and resolve every decision")
        if actions is not None and len(actions) != len(turns):
            raise ValueError("Unused scripted actions")
        if not isinstance(result, dict) or type(result.get("passed")) is not bool:
            raise ValueError("Task result requires a boolean passed field")
        evidence = result.get("evidence", {})
        if not isinstance(evidence, dict) or result.keys() - {"passed", "evidence"}:
            raise ValueError("Task result accepts passed and optional JSON object evidence")
        evidence = json.loads(_json(evidence))
        receipt.update(passed=result["passed"], outcome="PASS" if result["passed"] else "FAIL", evidence=evidence)
    except Exception as exc:
        receipt["error"] = {"type": type(exc).__name__, "message": str(exc)}
    finally:
        save()
    return receipt
