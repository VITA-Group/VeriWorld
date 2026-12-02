"""Read native input for one foreground Windows Unreal game window."""

import ctypes
from ctypes import wintypes as w
from pathlib import Path
import tempfile
import threading
import time

from native_input_scene import INPUT_LAYOUT, REPLAY_PHASES, hit_at, replay_control, spring_lane_centers


TITLE = "VeriWorld - Spring Line"
KEYS = {0x31: "Digit1", 0x32: "Digit2", 0x33: "Digit3", 0x20: "Space", 0x0D: "Enter", 0x52: "KeyR", 0x4e: "KeyN"}
PHASES = REPLAY_PHASES


def win_api():
    user = ctypes.WinDLL("user32", use_last_error=True)
    decls = {
        "GetForegroundWindow": (w.HWND, []), "IsWindowVisible": (w.BOOL, [w.HWND]),
        "GetClientRect": (w.BOOL, [w.HWND, ctypes.POINTER(w.RECT)]),
        "GetCursorPos": (w.BOOL, [ctypes.POINTER(w.POINT)]),
        "ClientToScreen": (w.BOOL, [w.HWND, ctypes.POINTER(w.POINT)]),
        "GetWindowThreadProcessId": (w.DWORD, [w.HWND, ctypes.POINTER(w.DWORD)]),
        "GetClassNameW": (ctypes.c_int, [w.HWND, w.LPWSTR, ctypes.c_int]),
        "GetWindowTextW": (ctypes.c_int, [w.HWND, w.LPWSTR, ctypes.c_int]),
        "SetWindowTextW": (w.BOOL, [w.HWND, w.LPCWSTR]),
        "GetAsyncKeyState": (ctypes.c_short, [ctypes.c_int]),
        "GetDpiForWindow": (w.UINT, [w.HWND]),
        "SetThreadDpiAwarenessContext": (w.HANDLE, [w.HANDLE]),
    }
    for name, (ret, args) in decls.items():
        method = getattr(user, name)
        method.restype, method.argtypes = ret, args
    return user


def game_window(user, pid):
    matches = []
    callback_type = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    @callback_type
    def visit(hwnd, unused):
        owner, cls, box = w.DWORD(), ctypes.create_unicode_buffer(128), w.RECT()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user.IsWindowVisible(hwnd):
            user.GetClassNameW(hwnd, cls, len(cls))
            if cls.value == "UnrealWindow" and user.GetClientRect(hwnd, ctypes.byref(box)):
                matches.append((box.right * box.bottom, hwnd))
        return True
    user.EnumWindows(visit, 0)
    if not matches:
        raise RuntimeError(f"Visible Unreal game window not found for PID {pid}.")
    return max(matches)[1]


class NativeInput:
    def __init__(self, pid, *, title=TITLE):
        self.user = win_api()
        self.pid = pid
        self.hwnd = game_window(self.user, pid)
        old = ctypes.create_unicode_buffer(512)
        self.user.GetWindowTextW(self.hwnd, old, len(old))
        self.old_title = old.value
        self.user.SetWindowTextW(self.hwnd, title)
        self.start = time.monotonic()
        self.seq = 0
        self.events, self.commands = [], []
        self.phase = "idle"
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.focused = False
        self.prime = True
        self.armed = True
        self.restart_pending = False
        self.held, self.started = {}, {}
        self.last_pointer = None
        self.last_geometry = None
        self.layout_size = None
        self.error = None
        self.thread = threading.Thread(target=self.run, daemon=True, name="Spring Line native input")
        self.thread.start()

    def phase_to(self, phase):
        with self.lock:
            if phase != self.phase:
                self.phase, self.armed, self.prime = phase, True, True

    def begin_round(self):
        with self.lock:
            self.events.clear()
            self.commands.clear()
            self.seq = 0
            self.start = time.monotonic()
            self.started.clear()
            self.held.clear()
            self.last_pointer = None
            self.phase, self.armed, self.prime = "idle", True, True
            self.restart_pending = False

    def drain(self):
        with self.lock:
            if self.error is not None:
                raise RuntimeError("Native input sampler failed") from self.error
            events, commands = self.events, self.commands
            self.events, self.commands = [], []
            return {"events": events, "commands": commands, "phase": self.phase, "hwnd": self.hwnd}

    def client_size(self):
        previous = self.user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        try:
            area = w.RECT()
            if self.user.GetClientRect(self.hwnd, ctypes.byref(area)) and area.right and area.bottom:
                return area.right, area.bottom
        finally:
            if previous:
                self.user.SetThreadDpiAwarenessContext(previous)
        return None

    def geometry(self):
        rect, origin, point = w.RECT(), w.POINT(0, 0), w.POINT()
        if not (self.user.GetClientRect(self.hwnd, ctypes.byref(rect)) and rect.right and rect.bottom
                and self.user.ClientToScreen(self.hwnd, ctypes.byref(origin))
                and self.user.GetCursorPos(ctypes.byref(point))):
            return None
        return {"width": rect.right, "height": rect.bottom, "origin_x": origin.x, "origin_y": origin.y,
                "dpi": self.user.GetDpiForWindow(self.hwnd)}, (point.x - origin.x, point.y - origin.y)

    def event(self, kind, source, geo, **fields):
        self.seq += 1
        self.events.append({"seq": self.seq, "t": (time.monotonic() - self.start) * 1000,
                            "type": kind, "phase": self.phase, "hwnd": self.hwnd, "pid": self.pid,
                            "foreground": self.focused, "source": source, **geo, **fields})

    def activate(self, code, via):
        if self.restart_pending:
            return
        if code in ("KeyN", "Replay") and self.phase in REPLAY_PHASES:
            control = replay_control(self.phase)
            entry = {"kind": control["kind"], "action": control["action"]}
            self.restart_pending = True
        elif not self.armed:
            return
        elif code == "Space" and self.phase in ("idle", "ready"):
            entry = {"kind": "replay", "action": {"trial": "replay"}}
        elif code in ("Digit1", "Digit2", "Digit3") and self.phase == "ready":
            entry = {"kind": "action", "action": {"spring": ("left", "center", "right")[int(code[-1]) - 1]}}
        elif code in ("Enter", "KeyR") and self.phase == "review":
            entry = {"kind": "review", "decision": "confirmed" if code == "Enter" else "revise"}
        else:
            return
        self.armed = False
        self.commands.append({**entry, "phase": self.phase, "via": via, "event_seq": self.seq})

    def pointer(self, point, geo):
        x, y = point
        centers = spring_lane_centers(geo["width"], geo["height"])
        code, rect = hit_at(x, y, geo["width"], geo["height"], centers, self.phase)
        return {"x": x, "y": y, "button": 0, "target": code, "rect": rect,
                "centers": centers, "projection": "fixed_front_camera_resting_ball_centers",
                "layout": INPUT_LAYOUT}

    def edge(self, vk, down, point, geo, basis):
        if self.restart_pending or self.phase not in REPLAY_PHASES:
            return
        if vk == 1:
            if self.layout_size != (geo["width"], geo["height"]):
                self.started.pop(vk, None)
                return
            if not (0 <= point[0] < geo["width"] and 0 <= point[1] < geo["height"]):
                self.started.pop(vk, None)
                return
            pointer = self.pointer(point, geo)
            code = pointer["target"]
            if not self.armed and code != "Replay":
                return
            self.event("pointerdown" if down else "pointerup", "GetAsyncKeyState", geo, **pointer, edge_basis=basis)
        else:
            code = KEYS[vk]
            if (not self.armed and code != "KeyN") or not (code == "KeyN"
                    or (code == "Space" and self.phase in ("idle", "ready"))
                    or (code.startswith("Digit") and self.phase == "ready")
                    or (code in ("Enter", "KeyR") and self.phase == "review")):
                return
            self.event("keydown" if down else "keyup", "GetAsyncKeyState", geo, code=code, edge_basis=basis)
        if down:
            self.started[vk] = code
        else:
            pressed = self.started.pop(vk, None)
            if code and pressed == code:
                self.activate(code, "pointer" if vk == 1 else "keyboard")

    def sample(self):
        if self.user.GetForegroundWindow() != self.hwnd:
            if self.focused and self.last_geometry:
                self.focused = False
                self.event("focuslost", "GetForegroundWindow", self.last_geometry)
            self.focused, self.prime = False, True
            return
        measured = self.geometry()
        if not measured:
            return
        geo, point = measured
        self.last_geometry = geo
        self.focused = True
        # Read only the game's bindings and only while this viewport owns focus.
        states = {key: self.user.GetAsyncKeyState(key) & 0xffff for key in (*KEYS, 1)}
        if self.prime:
            self.held = {key: bool(value & 0x8000) for key, value in states.items()}
            self.started.clear()
            self.last_pointer, self.prime = point, False
            return
        inside = 0 <= point[0] < geo["width"] and 0 <= point[1] < geo["height"]
        layout_ready = self.layout_size == (geo["width"], geo["height"])
        if point != self.last_pointer and inside and layout_ready and self.phase in REPLAY_PHASES and not self.restart_pending:
            self.event("pointermove", "GetCursorPos", geo, **self.pointer(point, geo))
        self.last_pointer = point
        for key, value in states.items():
            down, old = bool(value & 0x8000), self.held[key]
            self.held[key] = down
            if down != old:
                if down or key in self.started:
                    self.edge(key, down, point, geo, "sampled")
            elif not down and value & 1:
                # Windows observed a press and the key is already up. Both edges use
                # the sample time/position; no precise duration or path is recoverable.
                self.edge(key, True, point, geo, "latched_tap")
                self.edge(key, False, point, geo, "latched_tap")

    def run(self):
        try:
            self.user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
            while not self.stop.is_set():
                with self.lock:
                    self.sample()
                self.stop.wait(.004)
        except Exception as exc:
            self.error = exc

    def close(self):
        self.stop.set()
        self.thread.join()
        self.user.SetWindowTextW(self.hwnd, self.old_title)


async def _execute(engine, script):
    from release_engine import execute
    return await execute(engine, script)


async def install_native_input(engine, pid=None, *, title=TITLE):
    """Install after prepare_live built the world, once per foreground-capable game."""
    adapter = NativeInput(pid if pid is not None else engine._proc.pid, title=title)
    try:
        code = Path(__file__).with_name("native_input_scene.py").read_text(encoding="utf-8")
        size = adapter.client_size() or (960, 540)
        await _execute(engine, "import types,sys\nnative_hud=types.ModuleType('vw_native_hud')\n"
                       "sys.modules['vw_native_hud']=native_hud\nexec(" + repr(code) + ",native_hud.__dict__)\n"
                       f"native_hud.setup_hud()\nnative_hud.layout_hud{size!r}\nnative_hud.draw('idle','',1)")
        adapter.layout_size = size
    except Exception:
        adapter.close()
        raise
    engine._vw_native_input = adapter
    return {"hwnd": adapter.hwnd, "pid": adapter.pid}


async def begin_input_round(engine):
    engine._vw_native_input.begin_round()


async def capture_model_frame(engine, output_png):
    """Read the native model camera without changing visibility in the player's viewport."""
    from PIL import Image

    output_png = Path(output_png).resolve()
    output_png.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".model-frame-", dir=output_png.parent) as work:
        frame = Path(work) / "frame.png"
        await _execute(engine, "import vw_native_hud as hud\n"
                       f"hud.export_model_frame({work!r}, {frame.name!r}, {engine.width}, {engine.height})")
        with Image.open(frame) as image:
            if image.format != "PNG" or image.size != (engine.width, engine.height):
                raise OSError("The model camera returned an unexpected frame format or size.")
            image.verify()
        frame.replace(output_png)
    return output_png


async def set_native_phase(engine, phase, text="", *, round_number=None):
    if phase not in PHASES:
        raise ValueError(f"Unknown native input phase {phase!r}")
    await _execute(engine, f"import vw_native_hud as hud\nhud.draw({phase!r}, {text!r}, {round_number!r})")
    engine._vw_native_input.phase_to(phase)


async def poll_native_input(engine):
    adapter = engine._vw_native_input
    size = adapter.client_size()
    if size and size != adapter.layout_size:
        await _execute(engine, f"import vw_native_hud as hud\nhud.layout_hud{size!r}")
        adapter.layout_size = size
    return adapter.drain()


async def close_native_input(engine):
    adapter = getattr(engine, "_vw_native_input", None)
    if adapter is not None:
        adapter.close()
        engine._vw_native_input = None
        await _execute(engine, "import vw_native_hud as hud\nhud.close_hud()")
