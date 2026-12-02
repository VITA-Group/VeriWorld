"""Read a local game session and its operation journal in a separate native window."""

import argparse
import base64
import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageTk
from native_conversation import read_turn


ORIGINS = {"human": "Human", "computer_use": "Computer Use", "api": "Direct API",
           "direct_api": "Direct API", "automation_test": "Automation test"}
PRIVATE_FIELDS = {"password", "secret", "token", "api_key", "apikey", "access_token",
                  "refresh_token", "authorization", "proxy_authorization", "cookie", "set_cookie"}
ANSWER_LABELS = {"model": "Assistant · model response", "human_equivalent": "Player answer",
                 "computer_use_equivalent": "Player answer · computer use",
                 "automation_test_equivalent": "Automation test answer", "api_action_equivalent": "Game API answer"}


def printable(value):
    if isinstance(value, dict):
        return {key: ("[redacted]" if key.lower().replace("-", "_") in PRIVATE_FIELDS else printable(item))
                for key, item in value.items()}
    if isinstance(value, list):
        return [printable(item) for item in value]
    return value


def as_json(value):
    return json.dumps(printable(value), ensure_ascii=False, indent=2, allow_nan=False)


def preview_value(value):
    if isinstance(value, str) and value.startswith("data:") and "," in value:
        return f"[embedded {value.split(';', 1)[0][5:]}]"
    if isinstance(value, list):
        return [preview_value(item) for item in value]
    if isinstance(value, dict):
        return {k: preview_value(v) for k, v in value.items()}
    return value


def media_url(block):
    kind = block.get("type", "")
    value = block.get(kind, block.get("url", ""))
    return value.get("url", "") if isinstance(value, dict) else value


def media_bytes(url, manifest, folder):
    if isinstance(url, str) and url.startswith("data:"):
        header, separator, encoded = url.partition(",")
        if not separator or not header.endswith(";base64"):
            raise ValueError("Unsupported inline media encoding")
        return base64.b64decode(encoded, validate=True), header[5:].split(";")[0]
    entries = [manifest.get(url)] if isinstance(manifest, dict) else [
        e for e in manifest if isinstance(e, dict) and e.get("url") == url]
    for entry in entries:
        if isinstance(entry, dict) and entry.get("file"):
            relative = Path(entry["file"])
            path = (folder / relative).resolve(strict=True)
            if relative.is_absolute() or relative.drive or not path.is_relative_to(folder):
                raise ValueError("Media is outside this session")
            data = path.read_bytes()
            if entry.get("sha256") and hashlib.sha256(data).hexdigest() != entry["sha256"]:
                raise ValueError("Media digest differs from the journal")
            return data, entry.get("mime_type", "")
    raise ValueError("No local media was recorded for this URL")


def origin(event):
    via = str(event.get("via", "")).lower()
    if event.get("kind") in ("state", "round") or via in ("state", "runtime", "system"):
        return "Game state"
    if via == "model":
        return "VLM"
    if event.get("mode") == "automation_test":
        return "Automation test"
    if via in ("api", "direct_api", "http"):
        return "Direct API"
    mode = event.get("mode", "")
    return ORIGINS.get(mode, str(mode) or "Unknown")


def input_summary(item):
    raw = item.get("raw")
    edge = raw[-1] if isinstance(raw, list) and raw else raw
    if isinstance(edge, dict):
        kind = edge.get("type")
        if kind in ("pointerup", "pointerdown"):
            button = {0: "Left", 1: "Middle", 2: "Right"}.get(edge.get("button"), "Pointer")
            target = f" on {edge['target']}" if edge.get("target") else ""
            return f"{button} click at ({edge.get('x')}, {edge.get('y')}){target}"
        if kind in ("keyup", "keydown"):
            code = str(edge.get("code", "")).removeprefix("Digit").removeprefix("Key")
            return f"Key {code} {'released' if kind == 'keyup' else 'pressed'}"
    return "Direct API" if item.get("via") == "api" else str(item.get("label") or item.get("via") or "")


def response_summary(response):
    body = response.get("body") or {}
    parts = []
    if isinstance(body, dict):
        if type(body.get("accepted")) is bool:
            parts.append("accepted" if body["accepted"] else "rejected")
        if body.get("phase"):
            parts.append(str(body["phase"]))
        if body.get("step") is not None:
            parts.append(f"step {body['step']}")
        if body.get("error"):
            parts.append(str(body["error"]))
    if not parts and response.get("content_type"):
        parts.append(str(response["content_type"]))
    return "  ·  ".join(parts)


def score_summary(body):
    result = (body.get("result") or body.get("verifier")) if isinstance(body, dict) else None
    if not isinstance(result, dict):
        return ""
    fields = []
    if type(result.get("passed")) is bool:
        fields.append("PASS" if result["passed"] else "FAIL")
    if result.get("selected") is not None:
        fields.append(str(result["selected"]))
    peak = result.get("peak_cm", result.get("selected_peak_cm"))
    if type(peak) in (float, int):
        fields.append(f"{peak:.2f} cm")
    return "  ·  ".join(fields)


def semantic_controls(node):
    if isinstance(node, dict):
        if isinstance(node.get("action"), dict):
            yield node
        else:
            for child in node.values():
                yield from semantic_controls(child)
    elif isinstance(node, list):
        for child in node:
            yield from semantic_controls(child)


def recorded_image(base, observation):
    if not isinstance(observation, dict) or not isinstance(observation.get("file"), str):
        return None
    name = Path(observation["file"])
    if name.is_absolute() or name.drive or name.suffix.lower() != ".png":
        return None
    try:
        path = (base / name).resolve(strict=True)
        return path if path.is_relative_to(base) and path.is_file() else None
    except (ValueError, OSError, RuntimeError):
        return None


class Feed:
    def __init__(self, path):
        self.path = path
        self.offset = 0

    def read(self):
        """Only consume complete JSONL records. The writer may still be appending."""
        try:
            with self.path.open("rb") as stream:
                stream.seek(self.offset)
                records = []
                for line in stream:
                    if not line.endswith(b"\n"):
                        break
                    self.offset += len(line)
                    entry = json.loads(line)
                    if isinstance(entry, dict) and type(entry.get("seq")) is int:
                        records.append(entry)
                return records
        except FileNotFoundError:
            return []


def choose_placement(game, workareas):
    """Choose physical screen coordinates. Prefer an unobstructed side or another monitor."""
    gap = 10
    if game:
        gx, gy, gr, gb = game
        cx, cy = (gx + gr) // 2, (gy + gb) // 2
    else:
        cx, cy = workareas[0][:2]
    def distance(area):
        l, t, r, b = area
        return max(0, l - cx, cx - r) ** 2 + max(0, t - cy, cy - b) ** 2
    ordered = sorted(workareas, key=distance)
    l, t, r, b = ordered[0]
    width, height = min(530, r - l), min(760, b - t)
    if game:
        y = max(t, min(gy, b - height))
        sides = [(gr + gap, r - gr - gap), (l, gx - gap - l)]
        for x, space in sides:
            if space >= 388:
                w = min(width, space)
                return (x if x != l else gx - gap - w), y, w, height
        for l2, t2, r2, b2 in ordered[1:]:
            if (r2 <= gx or l2 >= gr or b2 <= gy or t2 >= gb) and r2 - l2 >= 388:
                w, h = min(530, r2 - l2), min(760, b2 - t2)
                return (r2 - w if r2 <= gx else l2), max(t2, min(gy, b2 - h)), w, h
        for y2, space in ((gb + gap, b - gb - gap), (t, gy - gap - t)):
            if space >= 450:
                return max(l, min(gx, r - width)), y2, width, min(height, space)
        # Both windows cannot fit side by side. Use the edge with most free space.
        return (r - width if r - gr >= gx - l else l), y, width, height
    return r - width, t, width, height


def show_window(root, hwnd):
    if os.name != "nt":
        root.geometry("530x700")
        root.deiconify()
        return
    from ctypes import wintypes as w
    user = ctypes.windll.user32

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("bounds", w.RECT), ("work", w.RECT), ("flags", w.DWORD)]

    def rect(box):
        return box.left, box.top, box.right, box.bottom

    areas = []
    enum_proc = ctypes.WINFUNCTYPE(w.BOOL, w.HANDLE, w.HDC, ctypes.POINTER(w.RECT), w.LPARAM)
    @enum_proc
    def collect(monitor, dc, rectangle, data):
        info = MonitorInfo()
        info.size = ctypes.sizeof(info)
        if user.GetMonitorInfoW(w.HANDLE(monitor), ctypes.byref(info)):
            areas.append(rect(info.work))
        return True
    user.EnumDisplayMonitors(None, None, collect, 0)
    bounds = w.RECT()
    game = rect(bounds) if hwnd and user.GetWindowRect(w.HWND(hwnd), ctypes.byref(bounds)) else None
    x, y, width, height = choose_placement(game, areas or [(0, 0, root.winfo_screenwidth(), root.winfo_screenheight())])
    root.geometry(f"{width}x{height}")
    root.update_idletasks()
    user.GetAncestor.restype = w.HWND
    outer = w.HWND(user.GetAncestor(w.HWND(root.winfo_id()), 2))
    # Map without activating the inspector. Once shown, a deliberate click may
    # focus it normally, so the game's foreground-only input sampler stays isolated.
    ex_style = -20
    flags = user.GetWindowLongW(outer, ex_style)
    user.SetWindowLongW(outer, ex_style, flags | 0x08000000)  # WS_EX_NOACTIVATE
    try:
        root.deiconify()
        root.update_idletasks()
        user.SetWindowPos(outer, None, x, y, width, height, 0x0014)  # NOACTIVATE | NOZORDER
    finally:
        user.SetWindowLongW(outer, ex_style, flags)


class Inspector:
    def __init__(self, root, session_path, feed_path):
        self.root = root
        self.session_path = session_path
        self.folder = session_path.parent.resolve()
        self.feed = Feed(feed_path)
        self.session = {}
        self.active_round = None
        self.version = None
        self.events = {}
        self.subsequent = {}
        self.latest = None
        self.latest_chat = None
        self.chat_turns = {}
        self.follow = tk.BooleanVar(value=True)
        self.tab = tk.StringVar(value="messages")
        self.history_open = tk.BooleanVar(value=False)
        self.photos = []
        self.media_widgets = []
        self.video_temp = None
        self.selected_ref = None
        self.media_folder = self.folder
        self.image = None
        self.current_request = self.current_response = None
        root.title("VeriWorld · API Inspector")
        root.minsize(352, 370)
        panel = ttk.Frame(root, padding=(12, 9))
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(4, weight=1)
        ttk.Label(panel, text="VLM conversation", font=("Segoe UI", 17, "bold")).grid(row=0, column=0, sticky="w")
        self.subtitle = ttk.Label(panel, text="Waiting for game session")
        self.subtitle.grid(row=1, column=0, sticky="w", pady=(0, 7))
        toolbar = ttk.Frame(panel)
        toolbar.grid(row=2, column=0, sticky="ew")
        for value, label in (("messages", "Messages"), ("transport", "Game API")):
            ttk.Radiobutton(toolbar, style="Toolbutton", text=label, variable=self.tab, value=value,
                            command=self.change_tab).pack(side="left")
        ttk.Checkbutton(toolbar, text="History", variable=self.history_open,
                        command=self.toggle_history).pack(side="right")
        history_box = ttk.Frame(panel)
        self.history_box = history_box
        history_box.grid(row=3, column=0, sticky="ew", pady=(3, 6))
        ttk.Checkbutton(history_box, text="Follow latest", variable=self.follow,
                        command=self.follow_latest).pack(anchor="e")
        self.history = ttk.Treeview(history_box, columns=("source", "operation"), show="headings",
                                    height=5, selectmode="browse")
        for name, label, width in (("source", "Origin", 105), ("operation", "Operation", 245)):
            self.history.heading(name, text=label)
            self.history.column(name, width=width, minwidth=75, stretch=(name == "operation"))
        scroll = ttk.Scrollbar(history_box, command=self.history.yview)
        self.history.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.history.pack(fill="x", expand=True)
        self.history.insert("", "end", iid="contract", values=("Session", "API contract and frame URL"))
        self.history.selection_set("contract")
        self.history.bind("<<TreeviewSelect>>", self.select)
        history_box.grid_remove()
        detail_box = ttk.Frame(panel)
        detail_box.grid(row=4, column=0, sticky="nsew")
        self.details = tk.Text(detail_box, wrap="word", bg="#ffffff", fg="#17222b",
                               font=("Consolas", 10), padx=11, pady=7, borderwidth=1, relief="solid",
                               highlightthickness=0, state="disabled", height=8, width=30)
        detail_scroll = ttk.Scrollbar(detail_box, command=self.details.yview)
        self.details.configure(yscrollcommand=detail_scroll.set)
        detail_scroll.pack(side="right", fill="y")
        self.details.pack(fill="both", expand=True)
        self.details.tag_configure("heading", font=("Segoe UI", 11, "bold"), foreground="#15585f", spacing1=7, spacing3=3)
        self.details.tag_configure("note", font=("Segoe UI", 10), foreground="#414f59")
        self.details.tag_configure("role", font=("Segoe UI", 11, "bold"), foreground="#15585f", spacing1=12, spacing3=3)
        self.details.tag_configure("message", font=("Segoe UI", 10), foreground="#14252d", spacing3=2)
        self.details.tag_configure("response", font=("Segoe UI", 11, "bold"), foreground="#7b452d", spacing1=12, spacing3=3)
        actions = ttk.Frame(panel)
        actions.grid(row=5, column=0, sticky="ew", pady=(6, 0))
        self.copy_request = ttk.Button(actions, text="Copy request", command=lambda: self.copy_current("request"))
        self.copy_response = ttk.Button(actions, text="Copy response", command=lambda: self.copy_current("response"))
        self.open_frame = ttk.Button(actions, text="Open frame", command=self.open_image)
        self.jump = ttk.Menubutton(actions, text="Jump to…")
        self.jump_menu = tk.Menu(self.jump, tearoff=False)
        self.jump.configure(menu=self.jump_menu)
        for btn in (self.copy_request, self.copy_response, self.open_frame):
            btn.pack(side="left", padx=(0, 4))
        self.status = ttk.Label(panel, text="", foreground="#435d64", wraplength=360)
        self.status.grid(row=6, column=0, sticky="ew")
        self.history.detach("contract")
        self.render()

    def toggle_history(self):
        if self.history_open.get():
            self.history_box.grid()
        else:
            self.history_box.grid_remove()

    def change_tab(self):
        show_chat = self.tab.get() == "messages"
        items = list(self.chat_turns.values()) if show_chat else ["contract", *self.events]
        self.history.set_children("", *items)
        self.history.heading("source", text="Source" if show_chat else "Origin")
        self.history.heading("operation", text="Turn" if show_chat else "Operation")
        selected = self.history.selection()
        if not selected or selected[0] not in items:
            latest = self.latest_chat if show_chat else self.latest
            if latest is None and not show_chat:
                latest = "contract"
            if latest is not None and str(latest) in items:
                self.history.selection_set(str(latest))
            elif selected:
                self.history.selection_remove(*selected)
        self.render()

    def follow_latest(self):
        latest = self.latest_chat if self.tab.get() == "messages" else self.latest
        if self.follow.get() and latest is not None:
            self.history.selection_set(str(latest))
            self.history.see(str(latest))
        elif self.follow.get() and self.tab.get() == "messages":
            self.history.selection_remove(*self.history.selection())
            self.render()

    def select(self, event=None):
        latest = self.latest_chat if self.tab.get() == "messages" else self.latest
        if self.history.selection() and self.history.selection()[0] != str(latest):
            self.follow.set(False)
        self.render()

    def copy(self, value):
        if value is None:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(value if isinstance(value, str) else as_json(value))
        self.status.configure(text="Copied to clipboard.")

    def copy_current(self, field):
        value = self.current_request if field == "request" else self.current_response
        if self.selected_ref:
            try:
                expanded = read_turn(*self.selected_ref, expand_media=True)
                value = (expanded[field] if field == "request" or expanded["has_raw_response"]
                         else (expanded["assistant"] or {}).get("content"))
                if value is None and field == "response" and expanded["has_raw_response"]:
                    value = "null"
                elif value is not None and not isinstance(value, str):
                    value = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
            except (OSError, ValueError, KeyError) as exc:
                self.status.configure(text=f"Could not restore the recorded JSON ({type(exc).__name__}).")
                return
        self.copy(value)

    def open_image(self):
        if not self.image:
            return
        path = recorded_image(self.folder, self.image)
        if path is None:
            self.status.configure(text="The saved frame is unavailable.")
            return
        try:
            expected = self.image.get("sha256")
            with path.open("rb") as f:
                if expected and hashlib.file_digest(f, "sha256").hexdigest() != expected:
                    self.status.configure(text="The saved frame no longer matches its recorded digest.")
                    return
            os.startfile(path)
        except OSError as exc:
            self.status.configure(text=f"Could not open this frame ({type(exc).__name__}).")

    def section(self, title, content, style=None):
        self.details.insert("end", title + "\n", "heading")
        self.details.insert("end", content + "\n", style or ())

    def render(self, keep_scroll=False):
        top = self.details.yview()[0] if keep_scroll else 0
        ids = self.history.selection()
        key = ids[0] if ids else "contract"
        self.current_request = self.current_response = self.image = None
        self.selected_ref = None
        self.media_folder = self.folder
        self.status.configure(text="")
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        for widget in self.media_widgets:
            widget.destroy()
        self.media_widgets.clear()
        self.photos.clear()
        self.jump_menu.delete(0, "end")
        if self.tab.get() == "messages":
            self.copy_request.configure(text="Copy request JSON")
            self.copy_response.configure(text="Copy response JSON")
            self.open_frame.pack_forget()
            self.jump.pack(side="right")
            item = self.events.get(key, {})
            self.display_mode = item.get("mode") or self.session.get("mode")
            try:
                if item.get("vlm_ref"):
                    relative = Path(item.get("round_dir") or ".")
                    round_folder = (self.folder / relative).resolve()
                    if relative.is_absolute() or relative.drive or not round_folder.is_relative_to(self.folder):
                        raise ValueError("Invalid round folder")
                    self.media_folder = round_folder
                    self.selected_ref = (round_folder, item["vlm_ref"])
                    vlm = read_turn(*self.selected_ref)
                else:
                    vlm = item.get("vlm")
                self.show_conversation(vlm, item)
            except (OSError, ValueError, KeyError) as exc:
                self.section("Conversation unavailable", f"Could not read this recorded turn ({type(exc).__name__}).", "note")
        elif key == "contract":
            self.jump.pack_forget()
            self.copy_response.configure(text="Copy response")
            self.open_frame.pack(side="left", padx=(0, 4))
            self.show_contract()
        elif key in self.events:
            self.jump.pack_forget()
            self.copy_response.configure(text="Copy response")
            self.open_frame.pack(side="left", padx=(0, 4))
            self.show_event(self.events[key])
        self.details.configure(state="disabled")
        self.details.yview_moveto(top)
        for btn, enabled in ((self.copy_request, self.current_request is not None),
                             (self.copy_response, self.current_response is not None),
                             (self.open_frame, recorded_image(self.folder, self.image) is not None)):
            btn.state(["!disabled" if enabled else "disabled"])

    def show_conversation(self, vlm, item):
        if not isinstance(vlm, dict) or not isinstance(vlm.get("request"), dict):
            self.section("Waiting for the task observation",
                         "The question and its observations appear here when the game is ready for an answer.", "note")
            self.jump.state(["disabled"])
            return
        self.jump.state(["!disabled"])
        req = vlm["request"]
        messages = req.get("messages") or []
        self.current_request = req
        self.current_response = vlm.get("response")
        if self.current_response is None:
            self.current_response = "null" if vlm.get("has_raw_response") else (vlm.get("assistant") or {}).get("content")
        visual = [p.get("type") for m in messages if isinstance(m, dict) and isinstance(m.get("content"), list)
                  for p in m["content"] if isinstance(p, dict)]
        n_img, n_vid = visual.count("image_url"), visual.count("video_url")
        meta = [str(req.get("model"))] if req.get("model") else []
        equivalent_kind = vlm.get("kind") == "equivalent"
        if equivalent_kind:
            label = {"human": "Human play", "computer_use": "Computer use", "api": "Direct API",
                     "automation_test": "Automation test"}.get(self.display_mode, "Recorded play")
            meta.insert(0, label + " · model-input preview")
        if n_img:
            meta.append(f"{n_img} image" + ("s" if n_img != 1 else ""))
        meta.append(f"{n_vid} video" + ("s" if n_vid != 1 else "") if n_vid else "No video")
        if not any(isinstance(m, dict) and m.get("role") == "system" for m in messages):
            meta.append("No system message")
        self.details.insert("end", "  ·  ".join(meta) + "\n", "note")
        last_user = max((i for i, m in enumerate(messages) if isinstance(m, dict) and m.get("role") == "user"), default=-1)
        manifest = vlm.get("media") or []
        for i, message in enumerate(messages):
            if not isinstance(message, dict):
                self.details.insert("end", as_json(preview_value(message)) + "\n")
                continue
            role = str(message.get("role", "Message")).title()
            suffix = " · current turn" if i == last_user else " · history" if role in ("User", "Assistant") else ""
            self.add_jump(f"message_{i}", f"{i + 1}. {role}{suffix}")
            self.details.insert("end", role + suffix + "\n", "role")
            self.show_message(message, manifest)
        reply = vlm.get("response")
        source = vlm.get("response_source")
        answer_heading = ANSWER_LABELS.get(source, "Task answer" if equivalent_kind else "Assistant response")
        self.add_jump("reply", answer_heading)
        equivalent = isinstance(source, str) and source.endswith("_equivalent")
        assistant = vlm.get("assistant")
        if reply is None and assistant is None:
            self.details.insert("end", answer_heading + "\n", "response")
            if vlm.get("status") == "transport_error":
                note = f"Request failed ({vlm.get('error_kind') or 'transport error'})."
            else:
                note = ("Waiting for an answer in Unreal." if equivalent_kind else "Awaiting model response.") if source == "pending" else "No reply recorded."
            self.details.insert("end", note + "\n", "note")
            return
        self.details.insert("end", answer_heading + "\n", "response")
        if equivalent:
            self.copy_response.configure(text="Copy answer JSON")
            operation = item if item.get("raw") else self.events.get(str(item.get("caused_by")), {})
            if operation.get("raw"):
                self.details.insert("end", input_summary(operation) + "  →  ", "note")
        has_choices = isinstance(reply, dict) and isinstance(reply.get("choices"), list) and bool(reply["choices"])
        if isinstance(assistant, dict) and (equivalent or not has_choices):
            self.show_message(assistant, manifest)
            return
        if has_choices:
            for index, choice in enumerate(reply["choices"]):
                if len(reply["choices"]) > 1:
                    self.details.insert("end", f"Choice {index + 1}\n", "note")
                msg = choice.get("message") if isinstance(choice, dict) else None
                if isinstance(msg, dict):
                    self.show_message(msg, manifest)
                else:
                    self.details.insert("end", as_json(preview_value(choice)) + "\n")
        elif isinstance(reply, dict) and "content" in reply:
            self.show_message(reply, manifest)
        else:
            self.details.insert("end", (reply if isinstance(reply, str) else as_json(preview_value(reply))) + "\n", "message")

    def add_jump(self, mark, label):
        self.details.mark_set(mark, "end-1c")
        self.details.mark_gravity(mark, "left")
        self.jump_menu.add_command(label=label, command=lambda: self.details.yview(mark))

    def show_message(self, msg, manifest):
        content = msg.get("content")
        if isinstance(content, list):
            i = 0
            while i < len(content):
                part = content[i]
                if isinstance(part, dict) and part.get("type") == "image_url":
                    j = i + 1
                    while j < len(content) and isinstance(content[j], dict) and content[j].get("type") == "image_url":
                        j += 1
                    self.show_images(content[i:j], manifest)
                    i = j
                    continue
                if isinstance(part, dict) and part.get("type") in ("text", "input_text", "output_text"):
                    self.details.insert("end", str(part.get("text", "")) + "\n", "message")
                elif isinstance(part, dict) and part.get("type") == "video_url":
                    self.show_video(part, manifest)
                else:
                    self.details.insert("end", as_json(preview_value(part)) + "\n")
                i += 1
        elif isinstance(content, str):
            self.details.insert("end", content + "\n", "message")
        elif content is not None:
            self.details.insert("end", as_json(preview_value(content)) + "\n")
        for k, v in msg.items():
            if k not in ("role", "content") and v is not None:
                self.details.insert("end", f"{k}\n" + as_json(preview_value(v)) + "\n")

    def show_images(self, parts, manifest):
        width = self.details.winfo_width()
        width = min(448, max(285, width - 48)) if width > 10 else 320
        group = ttk.Frame(self.details)
        self.media_widgets.append(group)
        columns = min(2, len(parts))
        for idx, part in enumerate(parts):
            url = media_url(part)
            try:
                data, _ = media_bytes(url, manifest, self.media_folder)
                with Image.open(io.BytesIO(data)) as im:
                    im.thumbnail((width // columns - 6, 195), Image.Resampling.LANCZOS)
                    photo = ImageTk.PhotoImage(im.copy(), master=self.root)
                self.photos.append(photo)
                widget = ttk.Label(group, image=photo, cursor="hand2")
                widget.bind("<Button-1>", lambda e, data=data: self.enlarge_image(data))
            except (OSError, ValueError, Image.DecompressionBombError):
                widget = ttk.Label(group, text="Recorded image unavailable locally.", wraplength=width // columns)
            widget.grid(row=idx // columns, column=idx % columns, padx=(0, 4), pady=2, sticky="w")
        self.details.window_create("end", window=group)
        self.details.insert("end", "\n")

    def enlarge_image(self, data):
        popup = tk.Toplevel(self.root)
        popup.title("Recorded VLM input image")
        with Image.open(io.BytesIO(data)) as im:
            im.thumbnail((int(self.root.winfo_screenwidth() * .8), int(self.root.winfo_screenheight() * .8)))
            photo = ImageTk.PhotoImage(im.copy(), master=popup)
        view = ttk.Label(popup, image=photo)
        view.photo = photo
        view.pack()

    def show_video(self, part, manifest):
        media_folder = self.media_folder
        def open_video():
            try:
                data, mime = media_bytes(media_url(part), manifest, media_folder)
                ext = {"video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov"}.get(mime)
                if ext is None:
                    raise ValueError("Unsupported local video type")
                if self.video_temp is None:
                    self.video_temp = tempfile.TemporaryDirectory(prefix="vw-inspector-media-", ignore_cleanup_errors=True)
                dest = Path(self.video_temp.name) / (hashlib.sha256(data).hexdigest() + ext)
                if not dest.exists():
                    dest.write_bytes(data)
                os.startfile(dest)
            except (OSError, ValueError) as e:
                self.status.configure(text=f"Video unavailable: {e}")
        btn = ttk.Button(self.details, text="Play recorded video", command=open_video)
        self.media_widgets.append(btn)
        self.details.window_create("end", window=btn)
        self.details.insert("end", "\n")

    def show_contract(self):
        session = self.session
        self.copy_request.configure(text="Copy frame URL")
        if session.get("prompt"):
            self.section("Task", session["prompt"], "note")
        port = session.get("api_port")
        if type(port) is int and 0 < port < 65536:
            base = f"http://127.0.0.1:{port}"
            self.current_request = base + "/api/frame.png"
            self.section("Live observation", f"GET {self.current_request}\nGET {base}/api/session")
        controls = list(semantic_controls(session.get("controls")))
        if controls:
            self.section("Supported actions", "\n".join(
                f"{c.get('code') or c.get('key') or c.get('label') or 'Action'}   "
                + json.dumps(printable(c["action"]), ensure_ascii=False) for c in controls))
            if session.get("id"):
                body = {"id": session["id"], "action": controls[0]["action"]}
                self.section("Action request format", "POST /api/action\n" + as_json(body))
        self.section("Inspect a play", "Play in the game window. Select a recorded operation above to see its input, API request and response.", "note")

    def show_event(self, item):
        self.copy_request.configure(text="Copy request")
        source = origin(item)
        label = str(item.get("label") or "Operation")
        self.section(f"#{item['seq']}  {label}", f"{source}  ·  {input_summary(item)}", "note")
        request = item.get("request")
        response = item.get("response") or {}
        if request:
            method = f"{request.get('method', '')} {request.get('path', '')}"
            channel = "Equivalent API" if item.get("simulated_request") and source != "Game state" else "API"
            self.details.insert("end", f"{channel}   {method}\n")
            action = (request.get("body") or {}).get("action")
            if action is not None:
                self.details.insert("end", json.dumps(printable(action), ensure_ascii=False) + "\n")
        if response:
            self.details.insert("end", f"Return   {response.get('status', '')}  {response_summary(response)}\n")
        update = self.subsequent.get(str(item["seq"]))
        if update:
            self.details.insert("end", f"Later    {response_summary(update.get('response') or {})}\n")
        score = score_summary((update.get("response") or {}).get("body")) if update else ""
        score = score or score_summary(response.get("body"))
        if score:
            self.details.insert("end", f"Result   {score}\n")
        if request is not None:
            self.current_request = request
            title = ("State snapshot" if source == "Game state" else
                     "Equivalent game API request" if item.get("simulated_request") else "API request")
            self.section(title, as_json(preview_value(request)))
        if item.get("response") is not None:
            self.current_response = item["response"]
            self.section("Recorded response", as_json(preview_value(self.current_response)))
        if item.get("raw") is not None:
            self.section("Recorded device input", as_json(item["raw"]))
        self.image = item.get("observation")
        if isinstance(self.image, dict) and self.image.get("file"):
            self.section("Frame before action" if source != "Game state" else "Recorded frame",
                         f"{self.image['file']}    {self.image.get('phase', '')}  step {self.image.get('step', '–')}")

    def index_conversation(self, item):
        ref = item.get("vlm_ref")
        if isinstance(ref, dict) and isinstance(ref.get("file"), str):
            turn_key = (item.get("round_dir") or ".", ref["file"])
            pending = ref.get("version", "request") == "request"
        else:
            vlm = item.get("vlm")
            if not isinstance(vlm, dict) or not isinstance(vlm.get("request"), dict):
                return
            req = vlm["request"]
            if not isinstance(req.get("messages"), list):
                return
            fingerprint = hashlib.sha256(json.dumps(req, ensure_ascii=False, sort_keys=True,
                                                    separators=(",", ":")).encode()).hexdigest()
            turn_key = (self.active_round or self.session.get("id"), fingerprint)
            pending = vlm.get("response_source", "pending") == "pending"
        old = self.chat_turns.get(turn_key)
        if old is not None:
            earlier = self.events[old]
            old_pending = (earlier["vlm_ref"].get("version") == "request" if earlier.get("vlm_ref") else
                           earlier["vlm"].get("response_source") == "pending")
            if pending or not old_pending:
                return
        key = str(item["seq"])
        self.chat_turns[turn_key] = key
        if old is None or str(self.latest_chat) == old:
            self.latest_chat = item["seq"]
        if old and self.tab.get() == "messages" and self.history.selection() == (old,):
            self.history.selection_set(key)

    def poll(self):
        try:
            try:
                stamp = self.session_path.stat().st_mtime_ns
            except FileNotFoundError:
                stamp = None
            if stamp is not None and stamp != self.version:
                session = json.loads(self.session_path.read_text(encoding="utf-8-sig"))
                if self.active_round is None or self.active_round == session.get("id"):
                    self.session = session
                    self.set_context()
                self.version = stamp
                if self.history.selection() == ("contract",):
                    self.render()
            records = self.feed.read()
            updated = set()
            changed_round = False
            for item in records:
                key = str(item["seq"])
                self.events[key] = item
                body = (item.get("response") or {}).get("body")
                if item.get("kind") == "round" and isinstance(body, dict) and body.get("id"):
                    if self.active_round != body["id"]:
                        self.latest_chat = None
                        changed_round = True
                    self.active_round = body["id"]
                    self.session = {**self.session, **body}
                    self.set_context()
                    if self.history.selection() == ("contract",):
                        self.render()
                elif isinstance(body, dict) and self.active_round and body.get("id") == self.active_round:
                    self.session.update({field: body[field] for field in ("phase", "round") if field in body})
                    self.set_context()
                vals = (origin(item), f"#{key}  {item.get('label') or 'Operation'}")
                ref = item.get("vlm_ref")
                if isinstance(ref, dict):
                    if ref.get("version") == "request":
                        stage = "Task input"
                    elif item.get("mode") in ("human", "computer_use"):
                        stage = "Player answer"
                    elif item.get("via") == "model":
                        stage = "Model response"
                    else:
                        stage = "Recorded reply"
                    vals = (stage, f"#{key}  {item.get('label') or 'Turn ' + str(ref.get('turn', ''))}")
                if self.history.exists(key):
                    self.history.item(key, values=vals)
                else:
                    self.history.insert("", "end", iid=key, values=vals)
                self.index_conversation(item)
                if origin(item) != "Game state":
                    self.latest = item["seq"]
                elif item.get("caused_by") is not None:
                    parent = str(item["caused_by"])
                    self.subsequent[parent] = item
                    updated.add(parent)
            conversation = self.tab.get() == "messages"
            if records and conversation:
                self.history.set_children("", *self.chat_turns.values())
            latest = self.latest_chat if conversation else self.latest
            if self.follow.get() and latest is not None and self.history.selection() != (str(latest),):
                self.follow_latest()
            elif conversation and self.follow.get() and changed_round and latest is None:
                self.follow_latest()
            elif not conversation and self.history.selection() and self.history.selection()[0] in updated:
                self.render(keep_scroll=True)
        except (OSError, ValueError) as exc:
            self.status.configure(text=f"Waiting for a readable journal ({type(exc).__name__}).")
        self.root.after(350, self.poll)

    def set_context(self):
        session = self.session
        mode = session.get("mode", "")
        name = session.get("task", "")
        round_label = f"Round {session['round']}" if session.get("round") is not None else ""
        self.subtitle.configure(text="  ·  ".join(str(v) for v in
            (name, round_label, ORIGINS.get(mode, mode), session.get("phase")) if v))
        self.root.title(" · ".join(v for v in ("API Inspector", name, round_label) if v))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--feed", required=True, type=Path)
    parser.add_argument("--session", required=True, type=Path)
    parser.add_argument("--game-hwnd", type=lambda s: int(s, 0))
    args = parser.parse_args()
    if os.name == "nt":
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    root = tk.Tk()
    root.withdraw()
    view = Inspector(root, args.session.resolve(), args.feed.resolve())
    view.poll()
    show_window(root, args.game_hwnd)
    root.mainloop()


if __name__ == "__main__":
    main()
