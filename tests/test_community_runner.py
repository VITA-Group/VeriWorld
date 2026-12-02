"""Exercise the extension ABI and model transport without a GPU or external service."""
import base64
from contextlib import asynccontextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from veriworld.community.runner import run_episode


TWO_TURNS = '''
from PIL import Image
from .helper import verdict

async def run(episode):
    path = episode.output / "viewport.jpg"
    for color in ("red", "blue"):
        Image.new("RGB", (4, 4), color).save(path)
        answer = await episode.ask("Choose a color", [path])
        if answer.get("color") not in ("red", "blue"):
            raise ValueError("Invalid color")
    return {"passed": verdict(answer), "evidence": {"last": answer["color"]}}
'''


@asynccontextmanager
async def engine_stub(build, port):
    yield object()


class CommunityRunnerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.unit = self.root / "color"
        self.unit.mkdir()
        (self.unit / "task.py").write_text(TWO_TURNS, encoding="utf-8")
        (self.unit / "helper.py").write_text('def verdict(answer): return answer == {"color":"blue"}\n', encoding="utf-8")
        self.task = SimpleNamespace(id="color", directory=self.unit, seeds=(3,), version=1)
        patcher = patch("veriworld.community.runner._runtime", engine_stub)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def episode(self, name, **controller):
        return await run_episode(self.task, seed=3, build=self.root / "stub", output=self.root / name,
                                 port=0, **controller)

    async def test_scripted_verdict_and_immutable_observations(self):
        red, blue = {"color": "red"}, {"color": "blue"}
        for suffix, second, outcome in (("hit", blue, "PASS"), ("miss", red, "FAIL")):
            row = await self.episode(suffix, actions=[red, second])
            self.assertEqual((row["controller"], row["outcome"]), ("scripted", outcome))
            self.assertEqual(row["evidence"]["last"], second["color"])
            images = [turn["images"][0] for turn in row["turns"]]
            self.assertNotEqual(images[0]["sha256"], images[1]["sha256"])
            for item in images:
                self.assertEqual(hashlib.sha256((self.root/suffix/item["path"]).read_bytes()).hexdigest(),
                                 item["sha256"])
            with self.assertRaises(FileExistsError):
                await self.episode(suffix, actions=[red, blue])
            self.assertEqual(json.loads((self.root/suffix/"receipt.json").read_text()), row)

    async def test_bad_actions_or_unused_actions_remain_unscored(self):
        valid = {"color": "blue"}
        for name, script in (("illegal", [{"color": "green"}]), ("missing", [valid]),
                             ("surplus", [valid] * 3)):
            row = await self.episode(name, actions=script)
            self.assertEqual(row["outcome"], "UNSCORED")
            self.assertIsNone(row["passed"])
            self.assertIn("error", row)
        (self.unit / "task.py").write_text("async def run(episode): return {'passed': True}\n", encoding="utf-8")
        self.assertEqual((await self.episode("no-question", actions=[]))["outcome"], "UNSCORED")

    async def test_task_must_return_a_boolean_verdict_and_json_evidence(self):
        for name, result in (
            ("numeric-verdict", "{'passed': 1}"),
            ("nonfinite-evidence", "{'passed': False, 'evidence': {'score': float('nan')}}"),
        ):
            with self.subTest(name=name):
                (self.unit / "task.py").write_text(
                    "async def run(episode):\n"
                    "    await episode.ask('Answer with a JSON object')\n"
                    f"    return {result}\n",
                    encoding="utf-8",
                )
                row = await self.episode(name, actions=[{"answer": "correct"}])
                self.assertEqual(row["outcome"], "UNSCORED")
                self.assertIsNone(row["passed"])

    def model_fixture(self, replies):
        received = []
        replies = iter(replies)

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
                answer, finish = next(replies)
                body = json.dumps({"model":"stub-v1", "choices":[{"message":{"role":"assistant", "content":answer},
                                                                   "finish_reason":finish}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        config = self.root/"model.json"
        config.write_text(json.dumps([{"name":"fixture", "model":"stub-v1", "api_key":"local-test-token",
                                       "base_url":f"http://127.0.0.1:{server.server_port}/v1"}]), encoding="utf-8")
        return received, config

    async def test_local_model_transport_and_incomplete_response(self):
        received, config = self.model_fixture([
            ([{"type": "text", "text": '{"color":"red"}'}], "stop"),
            ('{"color":"blue"}', "stop"),
            ('{}', "length"),
        ])
        row = await self.episode("wire", model="fixture", configs=config)
        self.assertEqual((row["outcome"], row["controller"]), ("PASS", "vlm"))
        self.assertEqual([m["role"] for m in received[1]["messages"]], ["user","assistant","user"])
        self.assertEqual(received[1]["messages"][1]["content"], row["turns"][0]["reply"])
        for turn, request in zip(row["turns"], received):
            content = request["messages"][-1]["content"]
            self.assertEqual(content[0]["text"], turn["prompt"])
            prefix, encoded = content[1]["image_url"]["url"].split(",", 1)
            self.assertEqual(prefix, "data:image/png;base64")
            archived = (self.root / "wire" / turn["images"][0]["path"]).read_bytes()
            self.assertEqual(base64.b64decode(encoded), archived)
            self.assertTrue(archived.startswith(b"\x89PNG"))
        bad = await self.episode("truncated", model="fixture", configs=config)
        self.assertEqual(bad["outcome"], "UNSCORED")
        self.assertEqual(bad["turns"][0]["finish_reason"], "length")
        self.assertNotIn("local-test-token", (self.root/"wire"/"receipt.json").read_text())

    async def test_system_instruction_and_image_only_decision(self):
        task = '''from PIL import Image

async def run(episode):
    episode.set_system_prompt("Name the color of the square in JSON.")
    first = await episode.ask("Are you ready?")
    frame = episode.output / "square.png"
    Image.new("RGB", (3, 3), "red").save(frame)
    second = await episode.ask(images=[frame])
    return {"passed": first == {"ready": True} and second == {"color": "red"}}
'''
        (self.unit / "task.py").write_text(task, encoding="utf-8")
        received, config = self.model_fixture([('{"ready":true}', "stop"), ('{"color":"red"}', "stop")])
        row = await self.episode("image-only", model="fixture", configs=config)
        self.assertEqual(row["outcome"], "PASS")
        self.assertEqual([turn["prompt"] for turn in row["turns"]], ["Are you ready?", None])
        self.assertEqual(row["system_prompt"], "Name the color of the square in JSON.")
        for request in received:
            self.assertEqual(request["messages"][0], {"role": "system", "content": row["system_prompt"]})
        last = received[-1]["messages"]
        self.assertEqual([m["role"] for m in last], ["system", "user", "assistant", "user"])
        self.assertEqual(last[1]["content"], [{"type": "text", "text": "Are you ready?"}])
        self.assertEqual([part["type"] for part in last[-1]["content"]], ["image_url"])
        _, encoded = last[-1]["content"][0]["image_url"]["url"].split(",", 1)
        archived = self.root / "image-only" / row["turns"][1]["images"][0]["path"]
        self.assertEqual(base64.b64decode(encoded), archived.read_bytes())
        scripted = await self.episode("same-player-task", actions=[{"ready": True}, {"color": "red"}])
        self.assertEqual((scripted["outcome"], scripted["system_prompt"]), ("PASS", row["system_prompt"]))

    async def test_empty_turn_and_late_instruction_are_unscored(self):
        for name, steps in (
            ("empty-turn", "    await episode.ask()"),
            ("late-instruction", "    await episode.ask('Choose a color')\n    episode.set_system_prompt('Changed')"),
        ):
            with self.subTest(name=name):
                (self.unit / "task.py").write_text(
                    f"async def run(episode):\n{steps}\n    return {{'passed': True}}\n",
                    encoding="utf-8",
                )
                row = await self.episode(name, actions=[{"color": "red"}])
                self.assertEqual(row["outcome"], "UNSCORED")
