"""Check community submissions through the release launcher's public CLI."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import run_task


class CommunityCliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "extra_benchmarks").mkdir()

    def add_unit(self, name):
        folder = self.root / "extra_benchmarks" / name
        folder.mkdir()
        manifest = {"id": name, "title": "Choose a lane", "description": "Choose the open lane.",
                    "version": 2, "seeds": [7, 11]}
        fixtures = [
            {"seed": 7, "actions": [{"lane": "left"}], "expected": "PASS"},
            {"seed": 7, "actions": [{"lane": "right"}], "expected": "FAIL"},
        ]
        (folder / "task.json").write_text(json.dumps(manifest), encoding="utf-8")
        (folder / "fixtures.json").write_text(json.dumps(fixtures), encoding="utf-8")
        (folder / "README.md").write_text("Choose an open lane.\n", encoding="utf-8")
        (folder / "task.py").write_text("raise AssertionError('offline CLI executed task code')\n"
                                        "async def run(episode): pass\n", encoding="utf-8")

    def invoke(self, *args):
        out = StringIO()
        with patch.object(run_task, "ROOT", self.root), patch.object(sys, "argv", ["run_task.py", *args]), redirect_stdout(out):
            code = run_task.main()
        return code, out.getvalue()

    def test_list_discovers_new_directory_alongside_paper_tasks(self):
        with patch.object(run_task, "runtime_path", side_effect=AssertionError("offline command resolved engine")):
            code, before = self.invoke("--list")
            self.assertEqual(code, 0)
            self.assertEqual(before.splitlines(), list(run_task.TASKS))
            self.add_unit("new_lane")
            code, after = self.invoke("--list")
            self.assertEqual(code, 0)
            self.assertEqual(after.splitlines(), [*run_task.TASKS, "extra/new_lane"])
            self.assertNotIn("new_lane", run_task.TASKS)

    def test_validate_and_dry_run_without_engine_or_provider(self):
        self.add_unit("new_lane")
        with patch.object(run_task, "runtime_path", side_effect=AssertionError("offline command resolved engine")):
            code, text = self.invoke("--validate-extra")
            self.assertEqual(code, 0)
            self.assertIn("extra/new_lane v2", text)
            code, text = self.invoke("--task", "extra/new_lane", "--model", "offline", "--dry-run")
            plan = json.loads(text)
            self.assertEqual((code, plan["seeds"], plan["controller"]), (0, [7], "vlm"))
            code, text = self.invoke("--task", "extra/new_lane", "--seed", "11", "--answer", '{"lane":"left"}', "--dry-run")
            plan = json.loads(text)
            self.assertEqual((code, plan["seeds"], plan["controller"]), (0, [11], "scripted"))
        self.assertFalse((self.root / "runs").exists())

    def test_fixture_reports_actual_results_and_sets_exit_status(self):
        self.add_unit("new_lane")
        engine = self.root / "dummy-engine"
        engine.touch()
        for outcome, expected_code in [("FAIL", 0), ("PASS", 1), ("UNSCORED", 1)]:
            with self.subTest(second_outcome=outcome):
                output = self.root / outcome.lower()
                runner = AsyncMock(side_effect=[{"outcome": "PASS"}, {"outcome": outcome}])
                with patch("veriworld.community.runner.run_episode", runner):
                    code, _ = self.invoke("--task", "extra/new_lane", "--test-extra", "--build", str(engine),
                                          "--port", "19994", "--output", str(output))
                self.assertEqual(code, expected_code)
                report = json.loads((output / "fixtures-report.json").read_text(encoding="utf-8"))
                self.assertEqual(report["matched"], expected_code == 0)
                self.assertEqual([row["expected"] for row in report["fixtures"]], ["PASS", "FAIL"])
                self.assertEqual([row["actual"] for row in report["fixtures"]], ["PASS", outcome])
                calls = [call.kwargs for call in runner.await_args_list]
                self.assertEqual([c["actions"] for c in calls], [({"lane": "left"},), ({"lane": "right"},)])
                self.assertEqual([c["seed"] for c in calls], [7, 7])
                self.assertEqual([row["receipt"] for row in report["fixtures"]],
                                 [f"{c['output'].name}/receipt.json" for c in calls])

    def test_paper_seed_default_and_override_reach_original_task(self):
        engine = self.root / "dummy-engine"
        config = self.root / "configs.json"
        engine.touch()
        config.touch()
        with patch("veriworld.common.load_configs", return_value=[SimpleNamespace(name="mock")]), \
                patch("veriworld.common.VLMClient.from_config"):
            for seed_args, expected in [((), 0), (("--seed", "19"), 19)]:
                with self.subTest(seed=expected):
                    code, text = self.invoke("--task", "PlaceOnBottom", "--model", "mock", "--configs", str(config),
                                             "--build", str(engine), "--dry-run", *seed_args)
                    plan = json.loads(text)
                    self.assertEqual(code, 0)
                    self.assertEqual(plan["task"], "PlaceOnBottom")
                    self.assertEqual(plan["seed"], expected)
                    args = plan["arguments"]
                    self.assertEqual(args[args.index("--seed") + 1], str(expected))


if __name__ == "__main__":
    unittest.main()
