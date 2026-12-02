"""Dispatch one fresh image-and-text turn via the public VeriWorld VLM client."""
import base64
import hashlib
import json
import sys
from pathlib import Path


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


class ModelReplyError(ValueError):
    """An incomplete provider response or a response outside the action contract."""


class ModelController:
    def __init__(self, source, config, model_name, max_tokens):
        sys.path.insert(0, str(source.resolve()))
        from veriworld.common import vlm

        if Path(vlm.__file__).resolve() != (source / "veriworld/common/vlm.py").resolve():
            raise ValueError("The loaded model client does not belong to --source.")
        matches = [c for c in vlm.load_configs(config) if c.name == model_name]
        if len(matches) != 1:
            raise ValueError("--model must select exactly one entry in the release model config.")
        self.config = matches[0]
        self.max_tokens = max_tokens
        self.client = vlm.VLMClient.from_config(self.config, max_retries=1)
        options = self.config.client_options
        self.expected = options.get("expected_model") or self.config.model
        self.contract = {
            "expected_model": self.expected,
            "requested_model": options.get("request_model", self.config.model),
            "settings_sha256": digest([self.config.base_url, self.config.model, options, self.config.extra_params]),
            "client_sha256": hashlib.sha256(Path(vlm.__file__).read_bytes()).hexdigest(),
            "max_tokens": max_tokens,
            "temperature_argument": 0,
        }

    def answer(self, prompt, png):
        image_url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
        message = {"role":"user","content":[{"type":"text","text":prompt},
                    {"type":"image_url","image_url":{"url":image_url}}]}
        try:
            text = self.client.chat([message], max_tokens=self.max_tokens, temperature=0)
        except Exception as exc:
            # A provider exception can contain credentials or an authenticated URL.
            raise ModelReplyError("provider_error:" + type(exc).__name__) from None
        raw = self.client.last_response or {}
        choices = raw.get("choices") or []
        parts = raw.get("content") or []
        refusal = bool(choices and (choices[0].get("message") or {}).get("refusal"))
        if isinstance(parts,list):
            refusal |= any(isinstance(p, dict) and p.get("type") == "refusal" for p in parts)
        return {"model": self.client.last_returned_model, "finish": self.client.last_raw_finish_reason,
                "refusal": refusal, "text": text if isinstance(text, str) else None}


def decode_reply(reply, expected):
    if reply["model"] != expected:
        raise ModelReplyError("model_identity_mismatch")
    if reply["refusal"]:
        raise ModelReplyError("provider_refusal")
    if str(reply["finish"]).lower() not in {"stop","end_turn","stop_sequence","finishreason.stop","finish_reason_stop"}:
        raise ModelReplyError("incomplete_response")
    def unique(pairs):
        result = dict(pairs)
        if len(pairs) != len(result):
            raise ValueError("duplicate field")
        return result
    try:
        return json.loads(reply["text"], object_pairs_hook=unique)
    except (ValueError, TypeError, RecursionError):
        raise ModelReplyError("invalid_json") from None
