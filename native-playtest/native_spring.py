"""Run Spring Line on one live Unreal connection. Each tick advances the CUDA simulation."""

import asyncio
from pathlib import Path

from native_input import capture_model_frame, close_native_input, install_native_input, poll_native_input, set_native_phase
from native_input_scene import SPRING_QUESTION
from spring_task import SpringGame, SpringTask, selected_lane
from spring_game import HORIZON, LINE_CM, OBSERVATION_STEPS, RATE_HZ, stiffnesses


class _LiveSpring(SpringGame):
    def __init__(self, engine):
        super().__init__(engine)
        self.lock = asyncio.Lock()
        self.phase = "ready"
        self.verifier = None
        self.scoring = None
        self.shot_started = None
        self.shot_end = None

    def snapshot(self):
        result = {"phase": self.phase, "step": self.state["step"]}
        if self.verifier is not None:
            result["verifier"] = dict(self.verifier)
        return result

    async def advance(self, steps=1):
        # The release verifier asks to advance the selected ball through its
        # entire flight. Supply that same final device readback after the
        # visible ticks have actually moved the ball and rendered the scene.
        if asyncio.current_task() is self.scoring:
            if steps != HORIZON or self.state["step"] != 0:
                raise RuntimeError("Unexpected selected-flight request from the release verifier.")
            self.shot_started.set_result(None)
            return await self.shot_end
        return await super().advance(steps)

    async def start_shot(self, lane):
        loop = asyncio.get_running_loop()
        self.shot_started = loop.create_future()
        self.shot_end = loop.create_future()
        self.scoring = loop.create_task(self.launch_selected(lane))
        await asyncio.wait((self.shot_started, self.scoring), return_when=asyncio.FIRST_COMPLETED)
        if self.scoring.done():
            self.scoring.result()
            raise RuntimeError("The release verifier finished before the selected flight began.")
        self.phase = "shot"

    async def stop_shot(self):
        if self.scoring is not None:
            self.scoring.cancel()
            # A failed launch has already been reported to its caller. Reset
            # must also be able to release that episode and start a fresh one.
            await asyncio.gather(self.scoring, return_exceptions=True)
        self.scoring = self.shot_started = self.shot_end = None


def _session(engine):
    game = getattr(engine, "_vw_live_spring", None)
    if game is None:
        raise RuntimeError("Prepare the Spring Line scene first.")
    return game


async def prepare_live(engine, seed: int, variant: str):
    """Build the scene once, or reuse its existing actors for a fresh episode."""
    stiffnesses(seed, variant)
    game = getattr(engine, "_vw_live_spring", None)
    if game is None:
        game = _LiveSpring(engine)
        engine._vw_live_spring = game
    async with game.lock:
        await game.stop_shot()
        await game.reset(seed, variant)
        game.phase = "ready"
        game.verifier = None
        return game.snapshot()


reset_live = prepare_live


async def start_trial(engine):
    game = _session(engine)
    async with game.lock:
        if game.phase not in ("ready", "choose"):
            raise ValueError("Wait for the current flight or reset the episode.")
        await game.begin()
        game.phase = "trial"
        return game.snapshot()


async def fire(engine, action: dict):
    lane = selected_lane(action)
    game = _session(engine)
    async with game.lock:
        if game.phase != "choose":
            raise ValueError("Choose one spring after the trial finishes.")
        await game.start_shot(lane)
        return game.snapshot()


async def tick_live(engine, steps: int):
    if type(steps) is not int or steps <= 0:
        raise ValueError("Use a positive integer number of fixed physics steps.")
    game = _session(engine)
    async with game.lock:
        if game.phase not in ("trial", "shot"):
            return game.snapshot()
        remaining = HORIZON - game.state["step"]
        state = await game.advance(min(steps, remaining))
        if state["step"] == HORIZON:
            if game.phase == "trial":
                if sum(peak > LINE_CM for peak in state["peak_cm"]) != 1:
                    raise RuntimeError("The native trial did not yield exactly one passing spring.")
                game.phase = "choose"
            else:
                game.shot_end.set_result(state)
                game.verifier = await game.scoring
                game.verifier["peak_cm"] = game.verifier["selected_peak_cm"]
                game.phase = "done"
        return game.snapshot()


class SpringLineTask(SpringTask):
    """Spring Line adapter for the shared native playtest runner."""

    protocol = "native-spring.v1"
    vlm_system = "Answer the question using the observed motion. Return one JSON object."
    question = SPRING_QUESTION
    vlm_auto_trial = True
    vlm_decision_phases = ("ready",)
    vlm_trial_steps = OBSERVATION_STEPS
    capture_model_frame = staticmethod(capture_model_frame)

    def vlm_turn(self, phase, observations):
        if phase != "ready" or len(observations) != len(self.vlm_trial_steps):
            return None
        times = ", ".join(f"{step / RATE_HZ:.3f}" for step in self.vlm_trial_steps)
        prompt = (f"The frames show one bounce at {times} seconds. The gold line is {LINE_CM:g} cm above the floor. "
                  f'{self.question} Return {{"spring":"left"}}, {{"spring":"center"}} or {{"spring":"right"}}.')
        return {"user_text": prompt, "images": observations}

    prompt = (SPRING_QUESTION + " Press Space to watch the bounce. Answer by clicking a spring or "
              "pressing 1 (left), 2 (center) or 3 (right). Replay or N starts a new game.")
    controls_contract = {"trial": {"key": "Space", "action": {"trial": "replay"}},
                         "lanes": SpringTask.controls,
                         "restart": {"key": "KeyN", "label": "Replay", "action": {"game": "restart"}},
                         "confirm": "Enter", "revise": "KeyR"}
    allowed_choices = [entry["action"] for entry in SpringTask.controls]
    rate_hz = RATE_HZ
    steps_per_tick = 4
    interface_sources = [Path(__file__).resolve().with_name(name) for name in (
        "native_spring.py", "spring_task.py", "native_input.py", "native_input_scene.py", "native_replay.py")]
    start_trial = staticmethod(start_trial)
    fire = staticmethod(fire)
    tick = staticmethod(tick_live)
    set_phase = staticmethod(set_native_phase)
    poll_input = staticmethod(poll_native_input)
    close_input = staticmethod(close_native_input)

    async def prepare_engine(self, engine):
        return await prepare_live(engine, self.seed, self.variant)

    async def reset_engine(self, engine, seed, variant):
        snapshot = await prepare_live(engine, seed, variant)
        self.seed, self.variant = seed, variant
        self.binding = self._fixture()
        return snapshot

    @staticmethod
    async def begin_input_round(engine):
        from native_input import begin_input_round
        return await begin_input_round(engine)

    @staticmethod
    async def install_input(engine, title="VeriWorld - Spring Line"):
        return await install_native_input(engine, title=title)

    @staticmethod
    def result_label(verifier):
        status = "CLEAR" if verifier["passed"] else "MISS"
        return f"{verifier['selected'].upper()}  |  {verifier['peak_cm']:.1f} cm  |  {status}"

    @staticmethod
    def verify_approval_receipt(path):
        from native_replay import verify_receipt
        return verify_receipt(path)
