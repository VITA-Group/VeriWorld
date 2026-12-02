"""Shared operation log and companion-window lifecycle for native game adapters."""

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


class OperationLog:
    def __init__(self, folder, mode, show):
        self.folder = folder
        self.mode = mode
        self.show = show
        self.path = folder / "operations.jsonl"
        self.path.touch(exist_ok=False)
        self.sequence = 0
        self.window = None
        self.hwnd = None

    def open(self, hwnd):
        self.hwnd = hwnd
        if not self.show or self.window is not None and self.window.poll() is None:
            return
        script = Path(__file__).with_name("native_inspector.py")
        self.window = subprocess.Popen([sys.executable, "-B", str(script), "--feed", str(self.path),
                                        "--session", str(self.folder / "receipt.json"),
                                        "--game-hwnd", str(hwnd)],
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def write(self, kind, label, via, request, response, *, raw=None, observation=None, equivalent=False,
              caused_by=None, vlm_ref=None, round_dir=None):
        self.sequence += 1
        entry = {"seq": self.sequence, "time": datetime.now(timezone.utc).isoformat(),
                 "mode": self.mode, "kind": kind, "label": label, "via": via, "raw": raw,
                 "request": request, "response": response, "simulated_request": equivalent}
        if observation is not None:
            entry["observation"] = observation
        if caused_by is not None:
            entry["caused_by"] = caused_by
        if vlm_ref is not None:
            entry.update(vlm_ref=vlm_ref, round_dir=round_dir)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False, allow_nan=False) + "\n")
        if kind in ("action", "review") and self.hwnd:
            self.open(self.hwnd)
        return self.sequence

    def close(self):
        if self.window and self.window.poll() is None:
            self.window.terminate()
            self.window.wait(timeout=5)


def input_edges(events, seq):
    if seq is None:
        return None
    release = next((e for e in reversed(events) if e["seq"] == seq), None)
    if not release:
        return None
    start_kind = {"keyup": "keydown", "pointerup": "pointerdown"}.get(release["type"])
    for earlier in reversed(events):
        if earlier["seq"] >= seq:
            continue
        if earlier["type"] == "focuslost" or earlier["phase"] != release["phase"]:
            break
        if (earlier["type"] == start_kind and earlier.get("code") == release.get("code")
                and earlier.get("target") == release.get("target")):
            return [earlier, release]
    return [release]
