import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from veriworld.community.catalog import CatalogError, load_catalog, load_task


class CatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.task = self.root / "two_steps"
        self.task.mkdir()
        self.manifest = {"id": self.task.name, "title": "Two steps", "version": 1,
                         "description": "Choose and confirm a door.", "seeds": [1, 3]}
        self.cases = [
            {"seed": 1, "actions": [{"door": "blue"}, {"confirm": True}], "expected": "PASS"},
            {"seed": 1, "actions": [{"door": "red"}, {"confirm": True}], "expected": "FAIL"},
        ]
        self.write("task.json", self.manifest)
        self.write("fixtures.json", self.cases)
        (self.task / "README.md").write_text("# Two steps\n", encoding="utf-8")
        (self.task / "task.py").write_text("raise AssertionError('must never be imported during discovery')\n"
                                           "async def run(episode): pass\n", encoding="utf-8")

    def write(self, name, value):
        (self.task / name).write_text(json.dumps(value), encoding="utf-8")

    def test_discover_multistep_without_running_code(self):
        (self.root / "README.md").write_text("Contribute a task.\n", encoding="utf-8")
        item = load_catalog(self.root)["two_steps"]
        self.assertEqual(item.directory, self.task.resolve())
        self.assertEqual(item.seeds, (1, 3))
        self.assertEqual(item.fixtures[0].actions, ({"door": "blue"}, {"confirm": True}))

    def test_ids_are_portable_and_do_not_shadow_standard_tasks(self):
        for bad_id in ("../two_steps", "nested/unit", "UNIT", "CON", "com1"):
            with self.subTest(id=bad_id), self.assertRaises(CatalogError):
                load_task(self.root, bad_id)
        with self.assertRaisesRegex(CatalogError, "conflicts"):
            load_catalog(self.root, reserved=("TwoSteps",))
        self.write("task.json", dict(self.manifest, id="other"))
        with self.assertRaisesRegex(CatalogError, "match directory"):
            load_task(self.root, "two_steps")

    def test_aggregate_missing_files_and_isolate_selected_unit(self):
        (self.root / "bad_a").mkdir()
        (self.root / "bad_b").mkdir()
        self.assertEqual(load_task(self.root, "two_steps").version, 1)
        with self.assertRaises(CatalogError) as caught:
            load_catalog(self.root)
        self.assertIn("bad_a", str(caught.exception))
        self.assertIn("bad_b", str(caught.exception))
        self.assertIn("task.json", str(caught.exception))

    def test_reject_invalid_or_contradictory_fixture_sequences(self):
        success, failure = self.cases
        for cases, reason in [
            ([success], "PASS and FAIL"),
            ([success, dict(failure, seed=3)], "same seed"),
            ([success, dict(failure, actions=success["actions"])], "repeated"),
            ([success, dict(failure, actions=[])], "nonempty"),
            ([success, dict(failure, actions=["right"])], "JSON objects"),
            ([success, dict(failure, seed=True)], "integer"),
            ([success, dict(failure, seed=404)], "declared"),
            ([success, dict(failure, expected="invalid")], "PASS or FAIL"),
        ]:
            with self.subTest(cases=cases):
                self.write("fixtures.json", cases)
                with self.assertRaisesRegex(CatalogError, reason):
                    load_task(self.root, "two_steps")

    def test_entrypoint_and_json_errors_name_the_file(self):
        (self.task / "task.py").write_text("def run(episode): pass", encoding="utf-8")
        with self.assertRaisesRegex(CatalogError, r"task\.py.*async def run"):
            load_task(self.root, "two_steps")
        (self.task / "task.json").write_text('{"id":"one","id":"two"}', encoding="utf-8")
        with self.assertRaisesRegex(CatalogError, r"task\.json.*duplicate"):
            load_task(self.root, "two_steps")

    def test_refuse_linked_task_directory(self):
        target = self.root / "elsewhere"
        self.task.rename(target)
        if os.name == "nt":
            # Junctions also work on Windows hosts without symlink privileges.
            subprocess.run(["cmd", "/d", "/c", "mklink", "/j", str(self.task), str(target)],
                           check=True, capture_output=True)
        else:
            self.task.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(CatalogError, "two_steps.*link"):
            load_task(self.root, "two_steps")


if __name__ == "__main__":
    unittest.main()
