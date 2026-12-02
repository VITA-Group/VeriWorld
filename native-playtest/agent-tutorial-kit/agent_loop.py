"""Run a closed-loop Tide Gates episode on the published VeriWorld Windows executable."""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import tempfile

from model_controller import ModelController, ModelReplyError, decode_reply, digest
from release_engine import launch
from tide_gates import TideGates, reference_actions

HERE = Path(__file__).resolve().parent
RELEASE_BINARY = "423264d1312305b84b23388dbb2f8a64f61a957172cc79eb0660e3624d9b8dcd"
HARNESSES = ("image","gauge","action-log")


def sha_file(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def save(path, data):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        json.dump(data, f, indent=2, allow_nan=False)
        f.write("\n")
    os.replace(tmp, path)


def observation(state, harness, actions):
    options = ", ".join(state["available_sources"])
    prompt = (
        f"Tide Gates. {state['goal']} Configure each available wave source once. "
        "Submit an absolute phase in degrees. The buoy marks the sampling position. "
        f"Available sources: {options}. Turn {state['step']+1} of {state['budget']}. "
        'Return only one JSON object with "source" and integer "phase_deg" (0, 90, 180, or 270).'
    )
    if harness == "gauge":
        prompt += f"\nBuoy signed crest at calibration time: {state['measurements']['signed_crest']:.5f}."
    if harness == "action-log":
        prompt += "\nAccepted commands so far: " + json.dumps(actions, separators=(",",":")) + "."
    return prompt


def validate_action(action, state):
    if (not isinstance(action,dict) or set(action) != {"source","phase_deg"}
            or action["source"] not in state["available_sources"]
            or type(action["phase_deg"]) is not int or action["phase_deg"] not in (0,90,180,270)):
        raise ModelReplyError("outside_action_contract")


def store_first_frame(cache, key, png):
    """Publish the first actual native PNG for this state; matched runs reuse those exact pixels."""
    cache.mkdir(exist_ok=True,parents=True)
    canonical = cache / (key+".png")
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as f:
        scratch = Path(f.name)
        f.write(png)
    try:
        try:
            os.link(scratch, canonical)
        except FileExistsError:
            pass
        chosen = canonical.read_bytes()
    finally:
        scratch.unlink(missing_ok=True)
    if not chosen.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Invalid frame in the matched-frame cache.")
    return chosen


async def run(args):
    output = args.output.resolve()
    binary_sha = sha_file(args.binary)
    if binary_sha != RELEASE_BINARY:
        raise ValueError("Use the documented Windows release F Shipping executable.")
    model = None
    if args.controller == "model":
        model = ModelController(args.source,args.model_config,args.model,args.max_tokens)
    controller = model.contract if model else {"script":args.controller}
    source_hash = digest({name:sha_file(HERE/name) for name in ("agent_loop.py","release_engine.py","tide_gates.py","tide_scene.py","shaders/tide.slang","model_controller.py")})
    binding = {"game":"Tide Gates","variant":args.variant,"seed":args.seed,
               "binary_sha256":binary_sha,"program_sha256":source_hash,"controller":controller,
               "controller_kind":args.controller,"source_engine_sha256":sha_file(args.source/"veriworld/infra/interactive/engine.py"),
               "resolution":[960,540]}
    output.mkdir(parents=True,exist_ok=False)
    trace = {"format":"veriworld.tide.episode.v1","status":"running","binding":binding,
             "harness":args.harness,"turns":[]}
    receipt = output/"episode.json"
    save(receipt,trace)
    actions=[]
    try:
        with tempfile.TemporaryDirectory(prefix="vw-tide-") as work:
            async with launch(args.source,args.binary,args.port,work) as engine:
                env = TideGates(engine)
                state = await env.reset(args.seed,args.variant)
                plans = reference_actions(args.seed,args.variant) if model is None else []
                trace["budget"] = state["budget"]
                for i in range(state["budget"]):
                    # Rendering is frozen at calibration time. Reuse the same observed UE pixels
                    # for a shared prefix even when temporal antialiasing differs between launches.
                    path = output/f"turn-{i+1:02d}.png"
                    actual = await env.stable_frame(path)
                    actual_path = Path(actual) if isinstance(actual,(str,Path)) else path
                    raw = actual_path.read_bytes()
                    key = digest([binary_sha,source_hash,binding["source_engine_sha256"],args.variant,args.seed,actions,
                                  state["available_sources"],round(state["measurements"]["signed_crest"],5),binding["resolution"]])
                    png = store_first_frame(args.frame_cache or output.parent/"matched-frames",key,raw)
                    path.write_bytes(png)
                    prompt=observation(state,args.harness,actions)
                    row={"turn":i+1,"before_crest":state["measurements"]["signed_crest"],"frame":path.name,
                         "fresh_frame_sha256":hashlib.sha256(raw).hexdigest(),"frame_sha256":hashlib.sha256(png).hexdigest(),
                         "prefix":actions.copy(),"state_key":key,"prompt":prompt}
                    trace["turns"].append(row)
                    save(receipt,trace)
                    if model:
                        reply=await asyncio.to_thread(model.answer,prompt,png)
                        row["reply"]=reply
                        action=decode_reply(reply,model.expected)
                    else:
                        action=dict(plans[i])
                        if args.controller=="contrast":
                            action["phase_deg"]=(action["phase_deg"]+180)%360
                    validate_action(action,state)
                    row["action"]=action
                    state=await env.step(action)
                    actions.append(action)
                    row["after_crest"]=state["measurements"]["signed_crest"]
                    save(receipt,trace)
                trace["verifier"]=await env.score()
                trace["status"]="PASS" if trace["verifier"]["passed"] else "FAIL"
                await env.stable_frame(output/"final.png")
    except ModelReplyError as exc:
        trace.update(status="UNSCORED",reason=str(exc))
    except Exception as exc:
        trace.update(status="UNSCORED",reason="runtime_error:"+type(exc).__name__)
        raise
    finally:
        save(receipt,trace)
    print(trace["status"],receipt)


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source",type=Path,required=True)
    cli.add_argument("--binary",type=Path,required=True)
    cli.add_argument("--output",type=Path,required=True,help="A new directory for this episode")
    cli.add_argument("--frame-cache",type=Path,help="Shared cache for identical observations across harnesses")
    cli.add_argument("--port",type=int,default=19581)
    cli.add_argument("--seed",type=int,default=0)
    cli.add_argument("--variant",choices=("single","twin"),default="twin")
    cli.add_argument("--harness",choices=HARNESSES,default="image")
    cli.add_argument("--controller",choices=("reference","contrast","model"),default="model")
    cli.add_argument("--model-config",type=Path)
    cli.add_argument("--model")
    cli.add_argument("--max-tokens",type=int,default=256)
    args=cli.parse_args()
    if args.controller=="model" and not (args.model_config and args.model):
        cli.error("For live requests, supply --model-config and --model. Offline controls use --controller reference or contrast.")
    if args.max_tokens<1:
        cli.error("--max-tokens must be positive.")
    asyncio.run(run(args))
