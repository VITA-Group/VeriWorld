"""Validate a native playtest receipt, then optionally rerun its physics on the release binary."""

import argparse
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import tempfile


def require(condition, message):
    if not condition:
        raise ValueError(message)


def file_sha(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def recorded_file(folder, name):
    require(isinstance(name, str) and name and Path(name).name == name, "Invalid evidence filename")
    path = (folder / name).resolve()
    require(path.parent == folder.resolve() and path.is_file(), f"Missing evidence: {name}")
    return path


def verify_profile(receipt, folder):
    hashes = receipt["native_files"]
    required = {"native_play.py", "native_spring.py", "spring_task.py", "native_input.py", "native_replay.py"}
    require(isinstance(hashes, dict) and required <= hashes.keys(), "Incomplete native interface snapshot")
    for name, expected in hashes.items():
        require(file_sha(recorded_file(folder / "interface", name)) == expected, f"Interface hash mismatch: {name}")
    binding = {key: value for key, value in receipt["binding"].items() if key != "seed"}
    profile = {"binding": binding, "files": hashes, "controls": receipt["controls"], "protocol": "native-spring.v1"}
    data = json.dumps(profile, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    require(hashlib.sha256(data).hexdigest() == receipt["profile"], "Interface fingerprint mismatch")
    if any(e.get("type", "").startswith("pointer") for e in receipt["input"]):
        helper = Path(__file__).with_name("native_input_scene.py")
        require(helper.is_file() and file_sha(helper) == hashes.get(helper.name),
                "Pointer mapping changed. Use this recording's frozen interface/native_replay.py for --trace-only.")
    for item in receipt["observations"]:
        require(file_sha(recorded_file(folder, item["file"])) == item["sha256"], "Observation frame hash mismatch")


def pointer_target(event):
    # This pure shared hit-test runs on host coordinates in client pixels. Never
    # execute code supplied in a receipt when validating an archived session.
    from native_input_scene import hit_at

    geometry = (event["x"], event["y"], event["width"], event["height"], event["centers"])
    layout = event.get("layout")
    require(layout in (None, "spring_replay_button_v1", "spring_restart_button_v2"), "Unknown viewport control layout")
    code, rect = hit_at(*geometry, phase=event["phase"], layout=layout) if layout else hit_at(*geometry)
    require(code == event.get("target") and rect == event.get("rect"), "Recorded pointer hit differs from geometry")
    return code


def activations(receipt):
    controls = receipt["controls"]
    lanes = {lane["code"]: lane["action"] for lane in controls["lanes"]}
    held = {}
    decided = {}
    prior_time = -1
    for seq, event in enumerate(receipt["input"], 1):
        require(type(event["seq"]) is int and event["seq"] == seq, "Native events missing or reordered")
        stamp = event["t"]
        require(type(stamp) in (int, float) and math.isfinite(stamp) and stamp >= 0 and stamp >= prior_time, "Invalid event clock")
        prior_time = stamp
        kind, phase = event["type"], event["phase"]
        if kind == "focuslost":
            held.clear()
            continue
        require(event.get("foreground") is True, "Gameplay input came from a background window")
        require(phase in ("idle", "observing", "ready", "scoring", "review", "finished", "replaying"), "Unknown input phase")
        require(type(event["width"]) is int and type(event["height"]) is int
                and event["width"] > 0 and event["height"] > 0, "Invalid client area")
        if kind in ("keydown", "keyup"):
            via = "keyboard"
            code = event["code"]
            key = (via, code)
        elif kind in ("pointermove", "pointerdown", "pointerup"):
            via = "pointer"
            code = pointer_target(event)
            if kind == "pointermove":
                continue
            require(event["button"] == 0, "Unexpected mouse button")
            key = (via, 0)
        else:
            raise ValueError(f"Unknown input event {kind}")
        edge = (event["hwnd"], phase, code)
        if kind in ("keydown", "pointerdown"):
            held[key] = edge
            continue
        if held.pop(key, None) != edge:
            continue
        value = None
        if phase == "ready" and code in lanes:
            value = lanes[code]
        elif "restart" in controls and ((via == "pointer" and code == "Replay")
                                       or (via == "keyboard" and code == controls["restart"]["key"])):
            value = controls["restart"]["action"]
        elif ((via == "keyboard" and code == controls["trial"]["key"]) or (via == "pointer" and code == "Replay")):
            if phase in ("idle", "ready"):
                value = controls["trial"]["action"]
            elif "restart" not in controls and phase in ("review", "finished"):
                value = {"replay": "shot"}
        elif via == "keyboard" and phase == "review" and code in (controls["confirm"], controls["revise"]):
            value = "confirmed" if code == controls["confirm"] else "revise"
        if value is not None:
            decided[seq] = (phase, via, value, event.get("sim_step"))
    return decided


def verify_episode(receipt):
    actions = receipt["actions"]
    scored = receipt["status"] == "completed"
    binding, controls = receipt["binding"], receipt["controls"]
    require(binding["game"] == receipt["task"] == "Spring Line" and binding["action_budget"] == 1,
            "Unexpected task or launch budget")
    lanes = [lane["action"] for lane in controls["lanes"]]
    require(lanes == [{"spring": lane} for lane in ("left", "center", "right")]
            and controls["trial"]["action"] == {"trial": "replay"}, "Unexpected native action contract")
    if "restart" in controls:
        require(controls["restart"] == {"key": "KeyN", "label": "Replay", "action": {"game": "restart"}}
                and "replay" not in controls and not receipt.get("replays"), "Unexpected Replay control contract")
    mode = receipt["mode"]
    require(mode in ("human", "api", "computer_use", "automation_test"), "Unknown participant mode")
    preparation = receipt.get("trial_preparation")
    if preparation is not None:
        require(isinstance(preparation, dict) and (preparation.get("phase"), preparation.get("step")) == ("idle", 0),
                "Invalid automatic observation")
        if preparation.get("source") == "replay":
            require("restart" in controls and type(receipt.get("round")) is int and receipt["round"] > 1
                    and isinstance(receipt.get("previous_id"), str) and receipt["previous_id"]
                    and receipt["previous_id"] != receipt["id"], "Replay observation must start a fresh round")
        else:
            require(preparation.get("source") == "harness" and mode in ("api", "automation_test"),
                    "Invalid observation source")
        datetime.fromisoformat(preparation["at"])
    decoded = activations(receipt)
    previous = 0
    for index, entry in enumerate(actions):
        phase, via, action = entry["phase"], entry["via"], entry["action"]
        step = entry["step"]
        first_trial = index == 0 and preparation is None
        require(phase == ("idle" if first_trial else "ready"), "Action issued in an invalid phase")
        require(type(step) is int and step == (0 if first_trial else binding["horizon"]), "Action at invalid simulation step")
        if action != controls["trial"]["action"]:
            require(not first_trial and index == len(actions) - 1 and action in lanes,
                    "One spring may be selected only after the trial")
        if via == "api":
            require(mode in ("api", "automation_test") and entry.get("event_seq") is None,
                    "Direct API action recorded as native input")
        else:
            seq = entry["event_seq"]
            require(type(seq) is int and seq > previous and mode != "api", "Unordered or ineligible native input")
            require(decoded.get(seq) == (phase, via, action, step), "Native input does not produce recorded action")
            previous = seq
    selected = bool(actions and actions[-1]["action"] in lanes)
    restart = receipt.get("restart")
    if restart is not None:
        check_restart(receipt, restart, decoded, previous, selected)
    if not scored:
        require(receipt["status"] == "restarted" and restart is not None and "restart" in controls
                and receipt["verifier"] is None and receipt["review"] is None,
                "An unscored restart cannot carry a score or review")
        return
    require(selected, "A scored round must observe a trial and choose a spring")
    verdict = receipt["verifier"]
    peak = verdict["selected_peak_cm"]
    lane = actions[-1]["action"]["spring"]
    require(type(peak) in (float, int) and math.isfinite(peak) and verdict["selected"] == lane
            and verdict["all_peak_cm"][lane] == peak and verdict.get("peak_cm", peak) == peak
            and verdict["line_cm"] == binding["line_cm"] and verdict["steps"] == binding["horizon"]
            and verdict["backend"] == "CUDA" and type(verdict["passed"]) is bool
            and verdict["passed"] == (peak > verdict["line_cm"]), "Inconsistent native verifier result")
    review = receipt["review"]
    if review is not None:
        seq = review["event_seq"]
        require(mode == "human" and type(seq) is int and seq > previous and review["profile"] == receipt["profile"]
                and review["decision"] in ("confirmed", "revise")
                and decoded.get(seq) == ("review", review["via"], review["decision"], binding["horizon"]),
                "Review cannot be traced to a human-mode native confirmation control")
    replays = receipt.get("replays", [])
    for i, replay in enumerate(replays):
        phase, via = replay["phase"], replay["via"]
        require(replay["action"] == {"replay": "shot"} and replay["step"] == binding["horizon"]
                and phase in ("review", "finished"), "Invalid post-score replay")
        if via == "api":
            require(mode in ("api", "automation_test") and replay.get("event_seq") is None and phase == "finished",
                    "Post-score API replay has an invalid participant or phase")
        else:
            seq = replay["event_seq"]
            require(type(seq) is int and seq > previous and mode != "api"
                    and decoded.get(seq) == (phase, via, replay["action"], binding["horizon"]),
                    "Post-score replay cannot be traced to a native control")
            previous = seq
            expected_phase = "finished"
            if mode == "human" and (review is None or seq < review["event_seq"]):
                expected_phase = "review"
            require(phase == expected_phase, "Post-score replay is inconsistent with the human review timeline")
        completion = {"completed_at", "matches", "peak_cm"}
        if completion.intersection(replay):
            require(completion <= replay.keys(), "Partial replay verification data")
            datetime.fromisoformat(replay["completed_at"])
            require(replay["matches"] is True and type(replay["peak_cm"]) in (float, int)
                    and math.isclose(replay["peak_cm"], peak, rel_tol=0, abs_tol=0.001),
                    "Replayed CUDA flight differs from the original selected shot")
        else:
            require(i == len(replays) - 1, "Later replay started before its predecessor finished")


def check_restart(receipt, restart, decoded, previous, selected):
    binding = receipt["binding"]
    mode = receipt["mode"]
    step, phase, via = restart["step"], restart["phase"], restart["via"]
    horizon = binding["horizon"]
    scored = receipt["status"] == "completed"
    review = receipt["review"]
    dispatch_phase = restart.get("phase_at_dispatch", phase)
    dispatch_step = restart.get("step_at_dispatch", step)
    require("restart" in receipt["controls"] and restart["action"] == {"game": "restart"}
            and type(step) is int and 0 <= step <= horizon and type(dispatch_step) is int
            and (("phase_at_dispatch" in restart) == ("step_at_dispatch" in restart))
            and (dispatch_phase, dispatch_step) == (receipt["phase"], receipt["step"]), "Invalid game restart")
    require(isinstance(restart["next_id"], str) and restart["next_id"] and restart["next_id"] != receipt["id"]
            and type(restart["next_seed"]) is int and restart["next_seed"] == binding["seed"] + 1,
            "Restart must lead to a fresh round ID and the next seed")
    require(type(receipt.get("round")) is int and receipt["round"] >= 1, "Missing round number")
    datetime.fromisoformat(restart["at"])
    if scored:
        expected_phase = "review" if mode == "human" and review is None else "finished"
        require(dispatch_phase == expected_phase and dispatch_step == horizon, "Post-score restart phase is inconsistent with the review")
    elif not receipt["actions"] and not receipt.get("trial_preparation"):
        require(dispatch_phase == "idle" and dispatch_step == 0, "Unplayed round must restart at idle")
    elif selected:
        require(dispatch_phase == "scoring" and 0 <= dispatch_step < horizon, "Interrupted shot has an invalid restart tick")
    else:
        require((dispatch_phase == "observing" and 0 <= dispatch_step < horizon) or (dispatch_phase == "ready" and dispatch_step == horizon),
                "Unscored trial has an invalid restart tick")
    if via == "api":
        require(mode in ("api", "automation_test") and restart.get("event_seq") is None
                and "phase_at_dispatch" not in restart, "Invalid API restart")
    else:
        seq = restart["event_seq"]
        if review:
            previous = max(previous, review["event_seq"])
        require(type(seq) is int and seq > previous and mode != "api"
                and decoded.get(seq) == (phase, via, restart["action"], step),
                "Restart cannot be traced to the recorded key or button")


def read_receipt(path, status="completed"):
    path = Path(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    require(data["format"] == "veriworld.native-playtest.v1" and data["status"] == status,
            f"Expected a {status} native playtest")
    verify_profile(data, path.resolve().parent)
    verify_episode(data)
    return data


def check_approval(receipt, human_approval):
    if receipt["mode"] in ("api", "computer_use") or receipt.get("approved_by_run") is not None:
        require(human_approval is not None, "Supply the original native --human-approval receipt")
        prior = read_receipt(human_approval)
        review = prior.get("review") or {}
        require(prior["mode"] == "human" and review.get("decision") == "confirmed"
                and prior["profile"] == receipt["profile"] and prior["id"] == receipt["approved_by_run"]
                and prior["id"] != receipt["id"], "Benchmark run does not match the human-approved native interface")
    return receipt


def verify_receipt(path, human_approval=None):
    return check_approval(read_receipt(path), human_approval)


def verify_restarted_receipt(path, human_approval=None):
    """Audit a round abandoned with Replay before its verifier returned a score."""
    return check_approval(read_receipt(path, status="restarted"), human_approval)


def rerun_physics(receipt, source, binary, port):
    from spring_task import SpringTask

    fixture = receipt["binding"]
    with tempfile.TemporaryDirectory(prefix="vw-native-replay-") as temp:
        work = Path(temp)
        task = SpringTask(source, binary, fixture["seed"], fixture["variant"], port, work / "cache")
        require(task.binding == fixture, "Installed release differs from the recorded physics fixture")
        actual = task.score(work / "shot", receipt["actions"][-1]["action"])
    expected = receipt["verifier"]
    require(all(actual[k] == expected[k] for k in ("passed", "selected", "backend", "peak_step", "steps", "line_cm")),
            "Fresh native verdict differs from the recording")
    require(all(math.isclose(actual["all_peak_cm"][lane], expected["all_peak_cm"][lane], rel_tol=0, abs_tol=0.001)
                for lane in ("left", "center", "right")), "Fresh CUDA peak differs by more than 0.001 cm")
    return {"passed": actual["passed"], "selected_peak_cm": actual["selected_peak_cm"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--human-approval", type=Path, help="Original confirmed human receipt for a benchmark run")
    parser.add_argument("--trace-only", action="store_true", help="Validate input, interface files, observations and verdict")
    parser.add_argument("--unscored-restart", action="store_true", help="Audit a discarded round's restart and inputs")
    parser.add_argument("--source", type=Path)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--port", type=int, default=19885)
    args = parser.parse_args()
    if not args.trace_only and not args.unscored_restart and not (args.source and args.binary):
        parser.error("Native physics replay requires --source and --binary")
    try:
        if args.unscored_restart:
            receipt = verify_restarted_receipt(args.receipt, args.human_approval)
            print(json.dumps({"session": receipt["id"], "status": "restarted", "scored": False,
                              "next_id": receipt["restart"]["next_id"], "next_seed": receipt["restart"]["next_seed"]},
                             indent=2))
            return
        receipt = verify_receipt(args.receipt, args.human_approval)
        report = {"session": receipt["id"], "mode": receipt["mode"], "events": len(receipt["input"]),
                  "actions": len(receipt["actions"]), "selected": receipt["verifier"]["selected"],
                  "passed": receipt["verifier"]["passed"]}
        if receipt.get("restart"):
            report["next_round_id"] = receipt["restart"]["next_id"]
        if not args.trace_only:
            report["fresh_release"] = rerun_physics(receipt, args.source, args.binary, args.port)
    except (OSError, TypeError, ValueError, KeyError, ImportError, RuntimeError) as exc:
        parser.exit(1, f"Replay failed: {exc}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
