"""Shared loopback launcher and capture helpers for the VeriWorld release."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import subprocess
import sys


def stdout(response):
    for _ in range(8):
        if not isinstance(response, dict):
            break
        for key in ("result", "stdout", "output"):
            if key in response:
                response = response[key]
                break
        else:
            break
    return str(response)


async def execute(engine, code):
    """Execute trusted game code on the engine's embedded Python interpreter."""
    reply = stdout(await engine.python_exec(code))
    if any(token in reply for token in ("Traceback (most recent call last)", "Python execution error", "[Exception]")):
        raise RuntimeError(reply)
    return reply


@asynccontextmanager
async def launch(source, binary, port, work, width=960, height=540):
    source, binary, work = (Path(path).resolve() for path in (source,binary,work))
    work.mkdir(parents=True,exist_ok=True)
    sys.path.insert(0,str(source))
    from veriworld.infra.interactive.engine import InteractiveEngine
    engine = InteractiveEngine(binary,port,width=width,height=height,extra_args=[
        "-RenderOffscreen","-unattended","-NoCrashDialog","-WebSocketAddress=127.0.0.1",
        "-UserDir="+str(work/"runtime")])
    try:
        await engine.start(connect_timeout=100,warmup_seconds=16)
        engine.ue.timeout = 90
        await engine.switch_level("Untitled")
        for _ in range(25):
            level = await execute(engine,"import unreal_runtime as ur\nprint('TUTORIAL_LEVEL '+ur.Engine.GameplayStatics.GetCurrentLevelName(True))")
            if "TUTORIAL_LEVEL Untitled" in level:
                break
            await asyncio.sleep(.5)
        else:
            raise RuntimeError("Could not load the capture level")
        yield engine
    finally:
        await engine.stop()


async def screenshot(engine, out_png):
    from veriworld.common.screenshot import capture_runtime_screenshot
    out_png = Path(out_png)
    return await capture_runtime_screenshot(engine,out_png.stem,out_png.parent)


async def start_recording(engine):
    reply = await execute(engine, f"import unreal_runtime as ur,json\nprint('TUTORIAL_REC '+json.dumps(ur.StartRecording(width={engine.width},height={engine.height},fps=30,bitrate=6500000,codec='h264')))")
    if "TUTORIAL_REC " not in reply:
        raise RuntimeError("Runtime failed to start recording: "+reply)
    return json.loads(reply.split("TUTORIAL_REC ")[-1])


async def stop_recording(engine, out_mp4):
    reply = await execute(engine, "import unreal_runtime as ur,json\nprint('TUTORIAL_REC '+json.dumps(ur.StopRecording()))")
    capture = json.loads(reply.split("TUTORIAL_REC ")[-1])
    native = Path(capture["full_path"])
    if not native.is_file() or native.stat().st_size < 1000:
        raise RuntimeError("Runtime recorded no video")
    out_mp4 = Path(out_mp4)
    out_mp4.parent.mkdir(parents=True,exist_ok=True)
    subprocess.run(["ffmpeg","-v","error","-y","-i",str(native),"-an","-c:v","libx264",
                    "-crf","23","-pix_fmt","yuv420p","-movflags","+faststart",str(out_mp4)],check=True)
    return out_mp4
