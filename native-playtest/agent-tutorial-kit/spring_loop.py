"""Ask a model to choose which spring clears the gold line, then test its choice in Unreal."""
import argparse
import asyncio
import base64
import hashlib
import tempfile
from pathlib import Path

from agent_loop import RELEASE_BINARY, save, sha_file, store_first_frame
from model_controller import ModelController, ModelReplyError, decode_reply, digest
from release_engine import launch
from spring_game import HORIZON, LANES, LINE_CM, OBSERVATION_STEPS, RATE_HZ, SpringGame

HERE = Path(__file__).resolve().parent
PROGRAM = ("spring_loop.py", "spring_game.py", "spring_scene.py", "shaders/springs.slang",
           "model_controller.py", "release_engine.py", "agent_loop.py")


def instruction(harness, peaks):
    times = ", ".join(f"{s / RATE_HZ:.3f}" for s in OBSERVATION_STEPS)
    text = (f"These four images show one trial at {times} seconds. Three identical balls are released together. "
            f"The gold line is {LINE_CM:g} cm above the floor. Choose the spring that sends its ball's center "
            'above the line. You can launch one ball. Return only {"spring":"left"}, {"spring":"center"}, or {"spring":"right"}.')
    if harness == "peaks":
        readings = ", ".join(f"{name} {peaks[name]:.2f} cm" for name in LANES)
        text += " Measured trial peak heights of the ball centers: " + readings + "."
    return text


class TrialController(ModelController):
    def answer_trial(self, prompt, pngs):
        content = [{"type": "text", "text": prompt}]
        for png in pngs:
            url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
            content.append({"type": "image_url", "image_url": {"url": url}})
        try:
            text = self.client.chat([{"role": "user", "content": content}],
                                    max_tokens=self.max_tokens, temperature=0)
        except Exception as exc:
            raise ModelReplyError("provider_error:" + type(exc).__name__) from None
        raw = self.client.last_response or {}
        choices = raw.get("choices") or []
        refusal = bool(choices and (choices[0].get("message") or {}).get("refusal"))
        parts = raw.get("content")
        if isinstance(parts, list):
            refusal |= any(isinstance(part, dict) and part.get("type") == "refusal" for part in parts)
        return {"model": self.client.last_returned_model, "finish": self.client.last_raw_finish_reason,
                "refusal": refusal, "text": text if isinstance(text, str) else None}


def selected_lane(action):
    if not isinstance(action, dict) or set(action) != {"spring"} or action["spring"] not in LANES:
        raise ModelReplyError("outside_action_contract")
    return action["spring"]


def binding_for(args, model):
    source = args.source.resolve()
    binary_hash = sha_file(args.binary)
    if binary_hash != RELEASE_BINARY:
        raise ValueError("Use the documented VeriWorld Windows release F executable.")
    return {"game": "Spring Line", "seed": args.seed, "variant": args.variant,
            "binary_sha256": binary_hash, "program_sha256": digest({f: sha_file(HERE / f) for f in PROGRAM}),
            "source_engine_sha256": sha_file(source / "veriworld/infra/interactive/engine.py"),
            "capture_sha256": sha_file(source / "veriworld/common/screenshot.py"),
            "resolution": [960, 540], "observation_steps": list(OBSERVATION_STEPS),
            "rate_hz": RATE_HZ, "horizon": HORIZON, "line_cm": LINE_CM, "action_budget": 1,
            "controller_kind": args.controller, "controller": model.contract if model else {"script": args.controller}}


async def episode(engine, args, model, binding, trace, receipt):
    output = receipt.parent
    game = SpringGame(engine)
    await game.reset(args.seed, args.variant)
    paths, peaks = await game.record_trial(output)
    winning = [lane for lane in LANES if peaks[lane] > LINE_CM]
    if len(winning) != 1:
        raise RuntimeError("Expected exactly one spring above the line.")
    fixture = {k: v for k, v in binding.items() if k not in ("controller_kind", "controller")}
    trace["trial"] = {"peak_cm": peaks, "peak_step": dict(zip(LANES, game.state["peak_step"])),
                      "backend": game.state["backend"], "stiffness_n_per_m": dict(zip(LANES, game.stiffness))}
    pngs = []
    for path, tick in zip(paths, OBSERVATION_STEPS):
        raw = path.read_bytes()
        key = digest([fixture, tick, peaks])
        png = store_first_frame(args.frame_cache or output.parent / "matched-frames", key, raw)
        path.write_bytes(png)
        pngs.append(png)
        trace["frames"].append({"step": tick, "file": path.name, "key": key, "sha256": hashlib.sha256(png).hexdigest(),
                                "fresh_sha256": hashlib.sha256(raw).hexdigest()})
    prompt = instruction(args.harness, peaks)
    trace["prompt"] = prompt
    save(receipt, trace)
    if model:
        trace["reply"] = await asyncio.to_thread(model.answer_trial, prompt, pngs)
        command = decode_reply(trace["reply"], model.expected)
    else:
        lane = winning[0] if args.controller == "reference" else min(LANES, key=peaks.get)
        command = {"spring": lane}
    trace["action"] = command
    lane = selected_lane(command)
    save(receipt, trace)
    trace["verifier"] = await game.launch_selected(lane, output / "selected-apex.png")
    trace["status"] = "PASS" if trace["verifier"]["passed"] else "FAIL"


async def run(args):
    model = TrialController(args.source, args.model_config, args.model, args.max_tokens) if args.controller == "model" else None
    binding = binding_for(args, model)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    receipt = output / "episode.json"
    trace = {"format": "veriworld.spring.episode.v1", "binding": binding, "harness": args.harness,
             "status": "running", "frames": []}
    if args.protocol_test:
        trace["test_context"] = {"kind": "loopback_protocol_test", "not_model_performance": True}
    save(receipt, trace)
    try:
        with tempfile.TemporaryDirectory(prefix="vw-spring-") as work:
            async with launch(args.source, args.binary, args.port, work) as engine:
                await episode(engine, args, model, binding, trace, receipt)
    except ModelReplyError as exc:
        trace.update(status="UNSCORED", reason=str(exc))
    except Exception as exc:
        trace.update(status="UNSCORED", reason="runtime_error:" + type(exc).__name__)
        raise
    finally:
        save(receipt, trace)
    print(trace["status"], receipt)


def options():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="New episode directory")
    parser.add_argument("--frame-cache", type=Path, help="Shared native input frames for paired replays")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--variant", choices=("base", "swap"), default="base")
    parser.add_argument("--harness", choices=("frames", "peaks"), default="frames")
    parser.add_argument("--controller", choices=("model", "reference", "contrast"), default="model")
    parser.add_argument("--port", type=int, default=19674)
    parser.add_argument("--model-config", type=Path)
    parser.add_argument("--model")
    parser.add_argument("--max-tokens", type=int, default=128)
    parser.add_argument("--protocol-test", action="store_true", help="Mark a simulated endpoint as protocol evidence")
    args = parser.parse_args()
    if args.controller == "model" and not (args.model_config and args.model):
        parser.error("Model episodes require --model-config and --model.")
    if args.max_tokens < 1 or (args.protocol_test and args.controller != "model"):
        parser.error("Use a positive token budget. --protocol-test is for simulated model replies.")
    return args


if __name__ == "__main__":
    asyncio.run(run(options()))
