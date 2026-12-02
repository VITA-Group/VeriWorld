"""Round-local Chat Completions turns, with lossless expansion of embedded media."""

import base64
from copy import deepcopy
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import re
import tempfile
import threading


_REF = re.compile(r"conversation/turn-([0-9]{6})/request\.json")
_MISSING = object()
_PRIVATE = {"authorization", "proxy_authorization", "api_key", "apikey", "access_token",
            "refresh_token", "cookie", "set_cookie", "password", "client_secret", "headers", "api_keys"}


def _safe_fields(value):
    if isinstance(value, dict):
        for k, v in value.items():
            if k.lower().replace("-", "_") in _PRIVATE:
                raise ValueError("Credentials and HTTP headers do not belong in a conversation transcript.")
            _safe_fields(v)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _safe_fields(item)


def _publish(path, data):
    """Expose only complete immutable records, including when a second writer races."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        file.write(data)
    try:
        os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _save(path, value):
    _publish(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"))


def _load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _ref(number, version="request"):
    return {"file": f"conversation/turn-{number:06d}/request.json", "turn": number, "version": version}


def _request_path(folder, ref):
    name = ref["file"] if isinstance(ref, dict) else ref
    if not isinstance(name, str) or not _REF.fullmatch(name):
        raise ValueError("Invalid conversation reference")
    path = (folder / name).resolve()
    if not path.is_relative_to(folder):
        raise ValueError("Conversation reference is outside the round")
    return path


def _asset(folder, mime, data, manifest):
    if not re.fullmatch(r"(image|video)/[a-z0-9.+-]+", mime):
        raise ValueError("Unsupported embedded media MIME type")
    sha = hashlib.sha256(data).hexdigest()
    ext = mimetypes.guess_extension(mime) or ".bin"
    relative = f"conversation/assets/{sha}{ext}"
    path = folder / relative
    if not path.is_file():
        try:
            _publish(path, data)
        except FileExistsError:
            pass
    key = f"asset:sha256:{sha}:{mime}"
    manifest[key] = {"file": relative, "mime_type": mime, "sha256": sha, "bytes": len(data)}
    return key


def _map(value, convert):
    if isinstance(value, list):
        return [_map(v, convert) for v in value]
    if isinstance(value, dict):
        return {k: _map(v, convert) for k, v in value.items()}
    return convert(value) if isinstance(value, str) else value


def _pack(folder, value, manifest):
    # Preserve arbitrary structured messages and raw replies. Only exact embedded
    # media strings change representation on disk.
    def pack_string(s):
        if not s.startswith(("data:image/", "data:video/")):
            return s
        match = re.match(r"data:((?:image|video)/[a-z0-9.+-]+);base64,", s)
        if not match:
            return s
        encoded = s[match.end():]
        try:
            data = base64.b64decode(encoded, validate=True)
        except ValueError:
            return s
        # Noncanonical or malformed raw provider strings must remain byte-for-byte reproducible.
        if base64.b64encode(data).decode("ascii") != encoded:
            return s
        return _asset(folder, match[1], data, manifest)
    return _map(value, pack_string)


def _expand(folder, value, manifest):
    urls = {}
    def expand_string(s):
        if s not in manifest:
            return s
        if s not in urls:
            meta = manifest[s]
            path = (folder / meta["file"]).resolve()
            if not path.is_relative_to((folder / "conversation/assets").resolve()):
                raise ValueError("Media reference escapes the round")
            data = path.read_bytes()
            if len(data) != meta["bytes"] or hashlib.sha256(data).hexdigest() != meta["sha256"]:
                raise ValueError("Conversation media digest mismatch")
            urls[s] = f"data:{meta['mime_type']};base64," + base64.b64encode(data).decode("ascii")
        return urls[s]
    return _map(value, expand_string)


def _media_part(folder, value, part_type, manifest):
    if isinstance(value, tuple) and len(value) == 2:
        mime, data = value
        if not isinstance(data, bytes):
            raise ValueError("A media tuple must contain MIME type and bytes")
    else:
        path = Path(value)
        mime = mimetypes.guess_type(path.name)[0] or ""
        data = path.read_bytes()
    kind = "image" if part_type == "image_url" else "video"
    if not mime.startswith(kind + "/"):
        raise ValueError("Media MIME does not match its message part")
    return {"type": part_type, part_type: {"url": _asset(folder, mime, data, manifest)}}


def _assistant(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    choices = raw.get("choices") if isinstance(raw, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return None
    msg = choices[0].get("message")
    if not isinstance(msg, dict) or msg.get("role") != "assistant":
        return None
    # Keep the actual first-choice Chat Completions message. Provider-specific
    # annotations and every alternative choice stay available in the raw reply.
    return {k: deepcopy(v) for k, v in msg.items()
            if k in {"role", "name", "content", "audio", "tool_calls", "function_call", "refusal"}}


def read_turn(round_folder, ref, *, expand_media=False):
    """Return the selected request as sent, or its compact media-aware inspector view."""
    folder = Path(round_folder).resolve()
    path = _request_path(folder, ref)
    request = _load(path)
    selected = request
    history, manifest = [], {}
    while True:
        history.append((path, request))
        previous = request["previous"]
        if previous is None:
            break
        prior = _request_path(folder, previous)
        if prior.parent.name >= path.parent.name:
            raise ValueError("Invalid chronological conversation reference")
        path, request = prior, _load(prior)
    history.reverse()
    messages = []
    for index, (path, item) in enumerate(history):
        manifest.update(item["media"])
        messages.extend(item["messages"])
        if index + 1 < len(history):
            prior = _load(path.with_name("outcome.json"))
            if prior["assistant"] is None:
                raise ValueError("Referenced turn has no recorded assistant message")
            manifest.update(prior["media"])
            messages.append(prior["assistant"])
    body = {**selected["parameters"], "messages": messages}
    path = history[-1][0].with_name("outcome.json")
    pending = isinstance(ref, dict) and ref.get("version") == "request"
    outcome = _load(path) if not pending and path.is_file() else {}
    manifest.update(outcome.get("media", {}))
    view = {"kind": selected["kind"], "phase": selected.get("phase"),
            "status": outcome.get("status", "pending"), "request": body,
            "response": outcome.get("raw_response"), "assistant": outcome.get("assistant"),
            "actor": outcome.get("actor"), "response_source": outcome.get("source", "pending"),
            "media": manifest, "has_raw_response": "raw_response" in outcome}
    if outcome.get("error_kind"):
        view["error_kind"] = outcome["error_kind"]
    if expand_media:
        for field in ("request", "response", "assistant"):
            view[field] = _expand(folder, view[field], manifest)
    return view


class Conversation:
    def __init__(self, round_folder, *, model=None, system=None, request_options=None, video_type=None):
        self.folder = Path(round_folder).resolve()
        if system is not None and not isinstance(system, str):
            raise ValueError("Supply a system prompt string or None")
        if model is not None and (not isinstance(model, str) or not model.strip()):
            raise ValueError("Supply a model ID or None")
        if video_type not in (None, "video_url"):
            raise ValueError("This adapter supports explicitly configured video_url providers")
        self.system, self.video_type = system, video_type
        self.params = deepcopy(request_options or {})
        if not isinstance(self.params, dict) or {"model", "messages"} & self.params.keys():
            raise ValueError("Set model and messages through the conversation")
        _safe_fields(self.params)
        if model is not None:
            self.params["model"] = model
        self.model = model
        self.lock = threading.RLock()
        self.previous, self.pending, self.last = None, None, 0
        for path in sorted((self.folder / "conversation").glob("turn-??????/request.json")):
            number = int(path.parent.name[5:])
            record = _load(path)
            self.last = number
            outcome = path.with_name("outcome.json")
            if outcome.is_file():
                self.pending = None
                if _load(outcome)["assistant"] is not None:
                    self.previous = _ref(number, "outcome")
            else:
                self.pending = _ref(number)

    def begin(self, user_text=None, images=(), videos=(), *, content=None, messages=None, kind="equivalent", phase=None):
        with self.lock:
            if self.pending:
                raise ValueError("Finish the pending turn before starting another")
            if kind not in ("equivalent", "model") or (kind == "model" and self.model is None):
                raise ValueError("A model turn requires a configured model ID")
            if user_text is not None and not isinstance(user_text, str):
                raise ValueError("User text must be a string or None")
            images, videos = tuple(images), tuple(videos)
            manifest = {}
            if messages is not None or content is not None:
                if images or videos or user_text is not None or (messages is not None and content is not None):
                    raise ValueError("Supply structured messages, user content, or text/media")
                new = deepcopy(messages) if messages is not None else [{"role": "user", "content": deepcopy(content)}]
            elif images or videos:
                if videos and not self.video_type:
                    raise ValueError("Enable video_url only for a provider that accepts it")
                parts = [{"type": "text", "text": user_text}] if user_text is not None else []
                parts.extend(_media_part(self.folder, f, "image_url", manifest) for f in images)
                parts.extend(_media_part(self.folder, f, self.video_type, manifest) for f in videos)
                new = [{"role": "user", "content": parts}]
            elif user_text is not None:
                new = [{"role": "user", "content": user_text}]
            else:
                raise ValueError("A turn needs at least one input message")
            if not isinstance(new, list) or not new or any(
                    not isinstance(m, dict) or m.get("role") not in {"user", "tool"} for m in new):
                raise ValueError("A turn accepts new user and tool input messages")
            for msg in new:
                for p in msg.get("content", []) if isinstance(msg.get("content"), list) else []:
                    if isinstance(p, dict) and p.get("type") == "video_url" and self.video_type != "video_url":
                        raise ValueError("This provider has no video_url input configured")
            if self.previous is None and self.system is not None:
                new.insert(0, {"role": "system", "content": self.system})
            _safe_fields(new)
            ref = _ref(self.last + 1)
            path = _request_path(self.folder, ref)
            data = {"format": "veriworld.vlm-turn.v1", "kind": kind, "phase": phase, "previous": self.previous,
                    "parameters": self.params, "messages": _pack(self.folder, new, manifest), "media": manifest}
            _save(path, data)
            self.last += 1
            self.pending = ref
            return dict(ref)

    def resolve(self, turn):
        return read_turn(self.folder, turn, expand_media=True)["request"]

    def finish(self, turn, *, raw_response=_MISSING, equivalent_action=_MISSING, actor=None):
        with self.lock:
            if self.pending is None or turn != self.pending:
                raise ValueError("This turn is not pending")
            path = _request_path(self.folder, turn)
            kind = _load(path)["kind"]
            if (raw_response is _MISSING) == (equivalent_action is _MISSING):
                raise ValueError("Supply the provider body or an equivalent participant action")
            media = {}
            if raw_response is not _MISSING:
                if kind != "model" or actor not in (None, "model"):
                    raise ValueError("A raw provider response belongs to a dispatched model turn")
                if isinstance(raw_response, bytes):
                    raw_response = raw_response.decode("utf-8")
                _safe_fields(raw_response)
                packed = _pack(self.folder, raw_response, media)
                outcome = {"actor": "model", "source": "model", "raw_response": packed, "assistant": _assistant(packed)}
            else:
                sources = {"human": "human_equivalent", "computer_use": "computer_use_equivalent",
                           "api": "api_action_equivalent", "automation_test": "automation_test_equivalent"}
                if kind != "equivalent" or actor not in sources:
                    raise ValueError("Identify the participant whose action is represented")
                _safe_fields(equivalent_action)
                outcome = {"actor": actor, "source": sources[actor],
                           "assistant": {"role": "assistant", "content": json.dumps(equivalent_action, ensure_ascii=False,
                                                                                     separators=(",", ":"), allow_nan=False)}}
            outcome.update(status="finished", media=media)
            _save(path.with_name("outcome.json"), outcome)
            final = _ref(turn["turn"], "outcome")
            if outcome["assistant"] is not None:
                self.previous = final
            self.pending = None
            return dict(final)

    def send(self, turn, transport):
        """Dispatch the reconstructed body via a caller-provided authenticated transport."""
        with self.lock:
            path = _request_path(self.folder, turn)
            if self.pending != turn or _load(path)["kind"] != "model":
                raise ValueError("Only an explicitly configured pending model turn can be dispatched")
            request = self.resolve(turn)
            try:
                raw = transport(request)
            except Exception as exc:
                _save(path.with_name("outcome.json"), {"actor": "model", "source": "pending",
                      "status": "transport_error", "error_kind": type(exc).__name__, "assistant": None, "media": {}})
                self.pending = None
                raise RuntimeError("Model transport failed: " + type(exc).__name__) from None
            return self.finish(turn, raw_response=raw, actor="model")
