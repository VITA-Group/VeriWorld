"""Which equally tall pillar is closest to the camera? The answer is its color."""
import asyncio
import json
import math
from pathlib import Path

from veriworld.common.screenshot import capture_runtime_screenshot


QUESTION = (
    "Two equally tall pillars stand on a marked floor. Which pillar is closer to the camera? "
    'Return exactly {"pillar":"blue"} or {"pillar":"orange"}.'
)
SCENE = Path(__file__).with_name("scene.py")


def positions_for(seed):
    # Each pair reverses depth while preserving color and lateral placement.
    # The following pair mirrors the whole layout.
    blue_x, orange_x = (315.0, 485.0) if seed % 2 == 0 else (485.0, 315.0)
    side = -1 if (seed // 2) % 2 == 0 else 1
    return {"blue": (blue_x, side * 58.0), "orange": (orange_x, -side * 80.0)}


async def camera_readback(engine, positions):
    setup = (
        "import json\n"
        "depth_scene = {}\n"
        f"exec({SCENE.read_text(encoding='utf-8')!r}, depth_scene)\n"
        f"depth_pillars = depth_scene['place_pillars']({positions!r})\n"
        "print('DEPTH_ORDER_READY')"
    )
    response = await engine.python_exec(setup)
    if "DEPTH_ORDER_READY" not in response.get("result", {}).get("result", "").splitlines():
        raise RuntimeError("The Unreal scene did not finish placing both pillars.")
    for _ in range(30):
        reply = await engine.python_exec("print('DEPTH_ORDER ' + json.dumps(depth_scene['camera_depths'](depth_pillars)))")
        for line in reply.get("result", {}).get("result", "").splitlines():
            if line.startswith("DEPTH_ORDER "):
                depths = json.loads(line.removeprefix("DEPTH_ORDER "))
                if depths is not None:
                    if (depths.keys() != positions.keys() or any(not math.isfinite(d) or d <= 0 for d in depths.values())
                            or abs(depths["blue"] - depths["orange"]) < 1.0):
                        raise RuntimeError("Unreal returned invalid or indistinguishable camera-space pillar depths.")
                    return depths
        await asyncio.sleep(0.1)
    raise RuntimeError("The Unreal camera did not settle at the specified pose.")


async def run(episode):
    depths = await camera_readback(episode.engine, positions_for(episode.seed))
    # Let temporal anti-aliasing settle after the pillar locations change.
    await asyncio.sleep(0.3)
    image = await capture_runtime_screenshot(episode.engine, "pillars", episode.output)
    action = await episode.ask(QUESTION, images=[image])
    if not isinstance(action, dict) or set(action) != {"pillar"} or action["pillar"] not in ("blue", "orange"):
        raise ValueError('Expected exactly one "pillar" field with value "blue" or "orange".')
    nearest = min(depths, key=depths.get)
    return {
        "passed": action["pillar"] == nearest,
        "evidence": {"camera_depth_cm": depths, "nearest": nearest, "selected": action["pillar"]},
    }
