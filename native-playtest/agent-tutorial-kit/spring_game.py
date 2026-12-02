"""Three one-sided springs integrated on the released runtime's CUDA device."""
import asyncio
import json
from pathlib import Path

from release_engine import execute, screenshot

HERE = Path(__file__).resolve().parent
LANES = ("left", "center", "right")
LINE_CM = 170.0
HORIZON = 180
OBSERVATION_STEPS = (0, 38, 60, 83)
RATE_HZ = 120


def stiffnesses(seed, variant):
    if type(seed) is not int or variant not in ("base", "swap"):
        raise ValueError("Use an integer seed and the base or swap variant.")
    # Three layouts rotate the materials across the same physical slots.
    strengths = (100.0 + seed % 5, 165.0 + seed % 7, 315.0 + seed % 11)
    offset = seed % len(LANES)
    values = list(strengths[offset:] + strengths[:offset])
    if variant == "swap":
        best = values.index(max(values))
        neighbor = (best + 1) % len(LANES)
        values[best], values[neighbor] = values[neighbor], values[best]
    return values


_GPU_SETUP = """
import json
import unreal_runtime as ur
spring_gpu = ur.SlangCudaPlugin.SlangCudaBlueprintLibrary
if not spring_gpu.IsSlangCudaInitialized():
    spring_gpu.InitializeSlangCuda()
spring_gpu.DestroyGPUBuffer('springs')
compile_info = spring_gpu.CompileShaderFromSource(spring_source, 'SpringFlight', 'VW_SpringFlight')
if not compile_info.bSuccess or spring_gpu.GetCurrentBackend() != 'CUDA':
    raise RuntimeError('CUDA shader compile failed: ' + str(compile_info.ErrorMessage))
spring_gpu.CreateFloatBuffer('springs', 28)

def flight_read(step):
    buf = list(spring_gpu.ReadBackFloatBuffer('springs'))
    if len(buf) != 28 or spring_gpu.GetCurrentBackend() != 'CUDA':
        raise RuntimeError('Spring device buffer unavailable')
    height = [buf[4 + 8*i] for i in range(3)]
    compression = [buf[10 + 8*i] for i in range(3)]
    peak = [buf[6 + 8*i] for i in range(3)]
    spring_render(height, compression)
    return {'step':step, 'time_s':step/120.0, 'ball_z_cm':height, 'compression_cm':compression,
            'peak_cm':peak, 'peak_step':[int(buf[11 + 8*i]) for i in range(3)],
            'backend':spring_gpu.GetCurrentBackend()}

def flight_begin(stiffness, enabled):
    buf = [0.0]*28
    for i in range(3):
        start = 4 + 8*i
        buf[start:start+8] = [28., 0., 28., stiffness[i], float(enabled[i]), 0., 36., 0.]
    spring_gpu.UploadFloatArray('springs',buf)
    spring_gpu.WaitForGPU()
    return flight_read(0)

def flight_advance(count,step):
    buf = list(spring_gpu.ReadBackFloatBuffer('springs'))
    buf[0] = float(count)
    buf[1] = float(step-count)
    spring_gpu.UploadFloatArray('springs',buf)
    ok = spring_gpu.ExecuteCompute1D('VW_SpringFlight', 3, 32)
    if ok is False:
        raise RuntimeError('Spring CUDA dispatch failed')
    spring_gpu.WaitForGPU()
    return flight_read(step)
"""


class SpringGame:
    def __init__(self, engine):
        self.engine = engine
        self.ready = False
        self.lane = None

    async def reset(self, seed=0, variant="base"):
        self.stiffness = stiffnesses(seed, variant)
        if not self.ready:
            scene = (HERE / "spring_scene.py").read_text(encoding="utf-8-sig")
            shader = (HERE / "shaders/springs.slang").read_text(encoding="utf-8-sig")
            script = "spring_source = " + repr(shader) + "\n" + scene + "\n" + _GPU_SETUP
            await execute(self.engine, "import types,sys\nspring_game = types.ModuleType('vw_spring_game')\n"
                          "sys.modules['vw_spring_game']=spring_game\nexec(" + repr(script) + ",spring_game.__dict__)")
            self.ready = True
        self.seed, self.variant = seed, variant
        return await self.begin()

    async def call_device(self, expression):
        reply = await execute(self.engine, "import vw_spring_game as game,json\nprint('SPRING_STATE '+json.dumps("
                              + expression + "))")
        for line in reversed(reply.splitlines()):
            if line.startswith("SPRING_STATE "):
                self.state = json.loads(line[len("SPRING_STATE "):])
                return self.state
        raise RuntimeError("Missing spring device readback.")

    async def begin(self, lane=None):
        if not self.ready or (lane is not None and lane not in LANES):
            raise ValueError("Reset the game and select an available spring.")
        self.lane = lane
        enabled = [lane is None or lane == s for s in LANES]
        return await self.call_device(f"game.flight_begin({self.stiffness!r}, {enabled!r})")

    async def advance(self, steps=1):
        current_step = self.state["step"]
        if type(steps) is not int or not 1 <= steps <= HORIZON - current_step:
            raise ValueError("Advance a positive number of fixed steps within the flight horizon.")
        return await self.call_device(f"game.flight_advance({steps}, {current_step + steps})")

    async def stable_frame(self, path):
        # This game advances solely on explicit dispatch. All actors rest between calls.
        await asyncio.sleep(0.13)
        return await screenshot(self.engine, Path(path))

    async def record_trial(self, folder):
        folder = Path(folder)
        frames = []
        await self.begin()
        for step in OBSERVATION_STEPS:
            if step:
                await self.advance(step - self.state["step"])
            path = folder / f"trial-{step:03d}.png"
            await self.stable_frame(path)
            frames.append(path)
        await self.advance(HORIZON - self.state["step"])
        return frames, dict(zip(LANES, self.state["peak_cm"]))

    async def launch_selected(self, lane, proof_frame=None):
        sample = self.state["peak_step"][LANES.index(lane)]
        await self.begin(lane)
        if proof_frame is not None and 0 < sample < HORIZON:
            await self.advance(sample)
            await self.stable_frame(proof_frame)
        state = await self.advance(HORIZON - self.state["step"])
        peak = state["peak_cm"][LANES.index(lane)]
        return {"passed": peak > LINE_CM, "selected": lane, "selected_peak_cm": peak, "line_cm": LINE_CM,
                "peak_step": state["peak_step"][LANES.index(lane)], "all_peak_cm": dict(zip(LANES, state["peak_cm"])),
                "steps": state["step"], "backend": state["backend"]}
