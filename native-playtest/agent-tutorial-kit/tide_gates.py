"""Tide Gates. Phase-control game running on the release's Slang/CUDA device."""
import asyncio
import json
import math
from pathlib import Path

from release_engine import execute, screenshot

HERE = Path(__file__).resolve().parent
GRID = 48
BASE = 1200


def reference_actions(seed, variant):
    """Geometric calibration. The score independently comes from the GPU buffer."""
    tx, ty = target_for(seed, variant)
    actions = []
    for name, sx in (("left",-108),("right",108)):
        rad = 2*math.pi*math.hypot(tx-sx,ty+72)/126
        phase = min((0,90,180,270),key=lambda deg: -math.cos(rad+math.radians(deg)))
        if name == "left" or variant=="twin":
            actions.append({"source":name,"phase_deg":phase})
    return actions


def target_for(seed, variant):
    # Both buoy positions must be reachable with the four legal phase settings.
    fixtures = [(-9,45),(-18,54),(0,36),(9,54),(18,63),(-9,81),(0,72),(9,45)]
    x,y=fixtures[seed%len(fixtures)]
    return (x + (54 if variant=="twin" else 0), y)


def extract(reply, tag):
    hits = [line[len(tag):] for line in reply.splitlines() if line.startswith(tag)]
    if not hits:
        raise RuntimeError("Missing engine marker "+tag+" in "+reply[:500])
    return json.loads(hits[-1])


class TideGates:
    def __init__(self, engine):
        self.engine=engine
        self._step=0

    async def reset(self, seed=0, variant="single"):
        if type(seed) is not int or variant not in ("single","twin"):
            raise ValueError("Use an integer seed and the single or twin variant.")
        self.seed,self.variant,self._step=seed,variant,0
        self.available=["left"] if variant=="single" else ["left","right"]
        self.budget=len(self.available)
        self.used=[]
        tx,ty=target_for(seed,variant)
        self.target=(tx,ty)
        ref={a["source"]:a["phase_deg"] for a in reference_actions(seed,"twin" if variant=="twin" else "single")}
        # Right transmitter is pre-calibrated in the single-control lesson.
        right_ref=min((0,90,180,270),key=lambda d:-math.cos(2*math.pi*math.hypot(tx-108,ty+72)/126+math.radians(d)))
        self.phases={"left":(ref['left']+180)%360,"right":right_ref if variant=="single" else (right_ref+180)%360}
        init = (HERE/"tide_scene.py").read_text(encoding="utf-8")
        header = "shader_path="+repr(str((HERE/"shaders/tide.slang").resolve()))+"\n"
        header += "initial="+repr([self.phases['left'],self.phases['right'],tx,ty])+"\n"
        reply=await execute(self.engine,header+init)
        info=extract(reply,"TIDE_SETUP ")
        if info["backend"]!="CUDA" or info['nodes']!=GRID*GRID:
            raise RuntimeError("The tutorial requires the CUDA backend and a full node buffer: "+str(info))
        await asyncio.sleep(1)
        return await self.observe()

    async def observe(self):
        reply=await execute(self.engine, """
import unreal_runtime as ur,json
g=ur.SlangCudaPlugin.SlangCudaBlueprintLibrary
buf=g.ReadBackFloatBuffer('nodes')
j=(24*48+24)*8
print('TIDE_OBS '+json.dumps({'crest':buf[j+5],'wave_height_cm':buf[j+6],'clock':buf[j+4],
                             'backend':g.GetCurrentBackend(),'node_count':len(buf)//8}))
""")
        state=extract(reply,"TIDE_OBS ")
        if state['node_count']!=GRID*GRID or state['backend']!='CUDA':
            raise RuntimeError("Lost the live GPU simulation")
        tx,ty=self.target
        return {"step":self._step,"budget":self.budget,"variant":self.variant,"seed":self.seed,
                "available_sources":[s for s in self.available if s not in self.used],"phases_deg":dict(self.phases),
                "goal":"Peak normalized crest of at least 0.84 at the buoy at calibration time.",
                "measurements":{"source_to_buoy_cm":{s:round(math.hypot(tx-sx,ty+72),2) for s,sx in [('left',-108),('right',108)]},
                                "wavelength_cm":126,"signed_crest":state["crest"],"wave_height_cm":state["wave_height_cm"]},
                "gpu":state}

    async def step(self, action):
        if (not isinstance(action,dict) or set(action)!={"source","phase_deg"}
                or action["source"] not in self.available or action["source"] in self.used
                or type(action["phase_deg"]) is not int or action["phase_deg"] not in (0,90,180,270)
                or self._step>=self.budget):
            raise ValueError("Select an unused available source and one of 0, 90, 180, 270 degrees.")
        idx=0 if action["source"]=="left" else 1
        reply=await execute(self.engine, f"""
import unreal_runtime as ur,math
g=ur.SlangCudaPlugin.SlangCudaBlueprintLibrary
buf=g.ReadBackFloatBuffer('nodes')
buf[{idx}*8+7]={math.radians(action["phase_deg"])}
g.UploadFloatArray('nodes',buf)
print("APPLIED_PHASE")
""")
        if "APPLIED_PHASE" not in reply:
            raise RuntimeError(reply)
        self.phases[action['source']]=action['phase_deg']
        self.used.append(action['source']);self._step+=1
        await asyncio.sleep(.22)
        return await self.observe()

    async def score(self):
        state=await self.observe()
        crest=state["measurements"]["signed_crest"]
        return {"passed":crest>=.84,"signed_crest":crest,"threshold":.84,"backend":state['gpu']['backend'],
                "actions_used":self._step}

    async def stable_frame(self, out_png):
        """Capture at the phase reference instant; replay the saved PNG for a paired comparison."""
        async def freeze(value):
            await execute(self.engine, f"""
import unreal_runtime as ur
g=ur.SlangCudaPlugin.SlangCudaBlueprintLibrary
buf=g.ReadBackFloatBuffer('nodes')
buf[4*8+7]={float(value)}
g.UploadFloatArray('nodes',buf)
""")
        await freeze(1)
        try:
            for _ in range(25):
                if abs((await self.observe())["gpu"]["clock"]) < 1e-5:
                    break
                await asyncio.sleep(.04)
            else:
                raise RuntimeError("Could not obtain a calibrated static observation")
            await asyncio.sleep(.3)
            return await screenshot(self.engine, out_png)
        finally:
            await freeze(0)
