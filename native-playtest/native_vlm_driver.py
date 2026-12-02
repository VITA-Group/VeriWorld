"""Send pending native playtest decisions to a configured Chat Completions model."""

import argparse
import ipaddress
import json
import math
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit

import requests

from native_release import default_source, validate_source


class DriverError(RuntimeError):
    pass


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def endpoint(value, local=False):
    parts = urlsplit(value)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment):
        raise DriverError("Expected an HTTP base URL without embedded credentials, query, or fragment.")
    if local and not is_loopback(parts.hostname):
        raise DriverError("The game API must be on loopback.")
    return value.rstrip("/")


def model_config(source, path, name):
    sys.path.insert(0, str(source.resolve()))
    from veriworld.common import vlm

    if Path(vlm.__file__).resolve() != (source / "veriworld/common/vlm.py").resolve():
        raise DriverError("The loaded model config reader does not belong to --source.")
    matches = [item for item in vlm.load_configs(path) if item.name == name]
    if len(matches) != 1:
        raise DriverError("--model must identify exactly one model config entry.")
    return matches[0]


def get_json(response, service):
    try:
        result = response.json()
    except ValueError:
        raise DriverError(f"{service} returned invalid JSON.") from None
    if not isinstance(result, dict):
        raise DriverError(f"{service} returned an invalid JSON object.")
    return result


def contains_credential(value, keys):
    if isinstance(value, str):
        return any(key in value for key in keys)
    if isinstance(value, list):
        return any(contains_credential(item, keys) for item in value)
    if isinstance(value, dict):
        return any(contains_credential(name, keys) or contains_credential(item, keys)
                   for name, item in value.items())
    return False


class Driver:
    def __init__(self, game_url, config, provider_timeout=None):
        self.game_url = endpoint(game_url, local=True)
        self.provider_url = endpoint(config.base_url) + "/chat/completions"
        self.model = config.client_options.get("request_model", config.model)
        keys = config.api_key if isinstance(config.api_key, list) else [config.api_key]
        self.keys = [key for key in keys if key]
        self.timeout = provider_timeout or float(config.client_options.get("timeout", 180))
        if not math.isfinite(self.timeout) or self.timeout <= 0:
            raise DriverError("Provider timeout must be positive and finite.")
        self.game = requests.Session()
        self.game.trust_env = False
        self.provider = requests.Session()
        if is_loopback(urlsplit(self.provider_url).hostname):
            self.provider.trust_env = False

    def close(self):
        self.provider.close()
        self.game.close()

    def game_get(self, path):
        return self.game.get(self.game_url + path, timeout=30, allow_redirects=False)

    def pending(self, wait_seconds, poll_seconds):
        end = time.monotonic() + wait_seconds
        while True:
            reply = self.game_get("/api/vlm/request")
            if reply.status_code == 200:
                envelope = get_json(reply, "The game")
                if envelope.get("dispatchable") is not True:
                    raise DriverError("This turn is a preview; the game did not authorize provider dispatch.")
                if (not isinstance(envelope.get("id"), str) or not envelope["id"]
                        or not isinstance(envelope.get("request"), dict) or envelope.get("turn") is None):
                    raise DriverError("The pending decision is missing its round, turn, or request.")
                return envelope
            if reply.status_code != 409:
                raise DriverError(f"The game request endpoint returned HTTP {reply.status_code}.")
            current = self.game_get("/api/session")
            if current.status_code != 200:
                raise DriverError(f"The game session endpoint returned HTTP {current.status_code}.")
            state = get_json(current, "The game")
            if state.get("mode") not in (None, "api", "automation_test", "model"):
                raise DriverError("The active session does not accept a model driver.")
            if state.get("status") == "completed":
                return None
            if state.get("status") in ("error", "interrupted", "unscored", "paused"):
                raise DriverError("The game paused or ended before another decision was available.")
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise DriverError("Timed out waiting for a pending model decision.")
            time.sleep(min(poll_seconds, remaining))

    def generate(self, prepared):
        if prepared.get("model") != self.model:
            raise DriverError("The prepared request model does not match the selected model config.")
        if prepared.get("stream"):
            raise DriverError("This driver requires a complete non-streaming Chat Completions response.")
        if not isinstance(prepared.get("messages"), list):
            raise DriverError("The game did not prepare Chat Completions messages.")
        # Endpoint and authentication come from the selected config. Everything in
        # the request body, including media, settings and history, comes from Unreal.
        for key in self.keys or [None]:
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            reply = self.provider.post(self.provider_url, headers=headers, json=prepared,
                                       timeout=self.timeout, allow_redirects=False)
            if reply.status_code != 429:
                break
        if not 200 <= reply.status_code < 300:
            raise DriverError(f"The provider returned HTTP {reply.status_code}. No model answer was submitted.")
        result = get_json(reply, "The model provider")
        # Never persist an authentication token reflected in a provider error or reply.
        if contains_credential(result, self.keys):
            raise DriverError("The provider echoed a configured credential. Its response was withheld.")
        return result

    def deliver(self, envelope, raw):
        body = {"id": envelope["id"], "turn": envelope["turn"], "response": raw}
        def post():
            return self.game.post(self.game_url + "/api/vlm/response", json=body, timeout=30, allow_redirects=False)
        try:
            reply = post()
        except (requests.Timeout, requests.ConnectionError):
            # Retry delivery of this exact answer only if its decision remains
            # pending. An uncertain delivery must never generate a second answer.
            pending = self.game_get("/api/vlm/request")
            if pending.status_code != 200:
                raise DriverError("Answer delivery is uncertain. Check the game's saved turn before resuming.") from None
            check = get_json(pending, "The game")
            if check.get("dispatchable") is not True or (check.get("id"), check.get("turn"), check.get("request")) != (
                    envelope["id"], envelope["turn"], envelope["request"]):
                raise DriverError("The pending decision changed during answer delivery.") from None
            reply = post()
        if reply.status_code == 422:
            raise DriverError("The game recorded the provider reply as unscored. Driver paused.")
        if reply.status_code == 409:
            raise DriverError("The game rejected a stale or duplicate turn. Driver paused.")
        if reply.status_code != 200 or get_json(reply, "The game").get("accepted") is not True:
            raise DriverError(f"The game did not accept the provider reply (HTTP {reply.status_code}).")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--game-url", default="http://127.0.0.1:18784")
    p.add_argument("--source", type=Path, default=default_source(), help="VeriWorld release checkout")
    p.add_argument("--model-config", type=Path, required=True, help="Release model_configs.json")
    p.add_argument("--model", required=True, help="Name of the model config entry")
    p.add_argument("--once", action="store_true", help="Send up to one prepared decision and exit")
    p.add_argument("--max-turns", type=int, default=12, help="Maximum provider decisions per invocation")
    p.add_argument("--wait-timeout", type=float, default=90, help="Seconds to wait for each pending decision")
    p.add_argument("--poll-interval", type=float, default=.5)
    p.add_argument("--provider-timeout", type=float, help="Override the configured completion timeout in seconds")
    args = p.parse_args()
    limits = [args.wait_timeout, args.poll_interval]
    if args.provider_timeout is not None:
        limits.append(args.provider_timeout)
    if args.max_turns < 1 or any(not math.isfinite(n) or n <= 0 for n in limits):
        p.error("Timeouts, polling interval, and turn limit must be positive.")
    driver = None
    try:
        validate_source(args.source)
        driver = Driver(args.game_url, model_config(args.source, args.model_config, args.model), args.provider_timeout)
        seen = set()
        budget = 1 if args.once else args.max_turns
        for _ in range(budget):
            envelope = driver.pending(args.wait_timeout, args.poll_interval)
            if envelope is None:
                print("Game complete.")
                return
            identifier = (envelope["id"], json.dumps(envelope["turn"], sort_keys=True))
            if identifier in seen:
                raise DriverError("The game repeated a decision already sent to this provider.")
            seen.add(identifier)
            driver.deliver(envelope, driver.generate(envelope["request"]))
            print(f"Accepted provider response for round {identifier[0]}, turn {identifier[1]}.", flush=True)
        print(f"Stopped at the configured limit of {budget} decision(s).")
    except requests.RequestException as exc:
        p.exit(1, f"Transport stopped ({type(exc).__name__}). Check the pending turn before resuming.\n")
    except (DriverError, ValueError, RuntimeError, OSError, ImportError) as exc:
        # Configuration load errors can include paths, but provider bodies/headers
        # must never be written to the terminal or game operation history.
        message = str(exc) if isinstance(exc, DriverError) else f"Configuration or runtime error ({type(exc).__name__})."
        p.exit(1, message + "\n")
    finally:
        if driver is not None:
            driver.close()


if __name__ == "__main__":
    main()
