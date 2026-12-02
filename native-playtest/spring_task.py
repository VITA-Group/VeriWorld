"""Native Spring Line adapter shared by keyboard, pointer and model players."""

import asyncio
import hashlib
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from types import SimpleNamespace

KIT = Path(__file__).resolve().parent / "agent-tutorial-kit"
sys.path.insert(0, str(KIT))

from agent_loop import store_first_frame
from model_controller import digest
from release_engine import launch
from spring_game import HORIZON, LANES, LINE_CM, OBSERVATION_STEPS, SpringGame, stiffnesses
from spring_loop import binding_for, instruction, selected_lane


_engine_lock = Lock()


class SpringTask:
    name = "Spring Line"
    controls = [
        {"code": f"Digit{number}", "label": lane.title(), "action": {"spring": lane}}
        for number, lane in enumerate(LANES, 1)
    ]

    def __init__(self, source: Path, binary: Path, seed: int, variant: str, port: int, frame_cache: Path):
        self.source = Path(source).resolve()
        self.binary = Path(binary).resolve()
        self.seed = seed
        self.variant = variant
        self.port = port
        self.frame_cache = Path(frame_cache).resolve()
        stiffnesses(seed, variant)
        paks = self.binary.parent.parent.parent / "Content" / "Paks"
        if not any(paks.glob("*.pak")):
            raise FileNotFoundError(f"Extract the complete release, including cooked game content in {paks}.")
        self.binding = self._fixture()

    def _fixture(self):
        args = SimpleNamespace(source=self.source, binary=self.binary, seed=self.seed,
                               variant=self.variant, controller="playtest")
        binding = binding_for(args, None)
        # spring_loop uses this controller-independent subset to match input PNG bytes.
        return {k: v for k, v in binding.items() if k not in ("controller", "controller_kind")}

    @asynccontextmanager
    async def _game(self):
        if self._fixture() != self.binding:
            raise RuntimeError("The native fixture changed after the playtest was configured.")
        for module in ("veriworld.infra.interactive.engine", "veriworld.common.screenshot"):
            loaded = sys.modules.get(module)
            expected = self.source / (module.replace(".", "/") + ".py")
            if loaded is not None and Path(loaded.__file__).resolve() != expected:
                raise RuntimeError(f"Restart the runner with the selected release source for {module}.")
        with tempfile.TemporaryDirectory(prefix="vw-spring-playtest-") as work:
            async with launch(self.source, self.binary, self.port, work) as engine:
                game = SpringGame(engine)
                await game.reset(self.seed, self.variant)
                yield game

    def prepare(self, folder: Path) -> dict:
        folder = Path(folder).resolve()
        folder.mkdir(parents=True, exist_ok=True)
        with _engine_lock:
            return asyncio.run(self._prepare(folder))

    async def _prepare(self, folder):
        async with self._game() as game:
            paths, peaks = await game.record_trial(folder)
        if sum(peak > LINE_CM for peak in peaks.values()) != 1:
            raise RuntimeError("The native trial did not yield exactly one passing spring.")
        frames = []
        for path, step in zip(paths, OBSERVATION_STEPS, strict=True):
            key = digest([self.binding, step, peaks])
            png = store_first_frame(self.frame_cache, key, path.read_bytes())
            path.write_bytes(png)
            frames.append({"file": path.name, "step": step, "sha256": hashlib.sha256(png).hexdigest()})
        return {"prompt": instruction("frames", peaks), "frames": frames, "binding": self.binding.copy()}

    def score(self, folder: Path, action: dict) -> dict:
        lane = selected_lane(action)
        folder = Path(folder).resolve()
        folder.mkdir(parents=True, exist_ok=True)
        with _engine_lock:
            return asyncio.run(self._score(folder, lane))

    async def _score(self, folder, lane):
        proof = folder / "selected-apex.png"
        async with self._game() as game:
            # Reproduce the trial before the selected shot: launch_selected takes the
            # proof frame at the chosen lane's measured trial peak step.
            await game.advance(HORIZON)
            verdict = await game.launch_selected(lane, proof)
        if not proof.is_file():
            raise RuntimeError("The native launch did not produce its proof frame.")
        return {**verdict, "peak_cm": verdict["selected_peak_cm"], "image_file": proof.name}
