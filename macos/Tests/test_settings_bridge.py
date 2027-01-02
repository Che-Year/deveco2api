import json
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

BRIDGE = Path(__file__).resolve().parents[1] / "settings_bridge.py"


class SettingsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.toml"
        self.path.write_text('[deveco]\ncustom = 23\n[deveco.model_aliases]\nfoo = "m"\n')

    def call(self, payload=None):
        result = subprocess.run(
            [sys.executable, "-B", str(BRIDGE), str(BRIDGE.parents[1]), str(self.path)],
            input=json.dumps(payload), capture_output=True, text=True, check=True,
        )
        return json.loads(result.stdout)

    def test_latest_auth_and_concurrent_alias_survive(self):
        before = self.call()
        self.path.write_text(self.path.read_text() + 'bar = "z"\n[deveco.auth]\naccess_token = "new"\n')
        result = self.call({"original": before["aliases"], "aliases": {"foo": "new"}, "fields": {"port": 3456}})
        self.assertEqual(result["aliases"], {"foo": "new", "bar": "z"})
        self.assertEqual(result["port"], 3456)
        stored = tomllib.loads(self.path.read_text())
        self.assertEqual(stored["deveco"]["custom"], 23)
        self.assertEqual(stored["deveco"]["auth"]["access_token"], "new")
        self.assertNotIn("access_token", result)

    def test_conflict_cycle_and_empty_target_are_atomic(self):
        before = self.path.read_bytes()
        for original, aliases in [({"foo": "prior"}, {}), ({}, {"a": "b", "b": "a"}), ({}, {"a": ""})]:
            result = self.call({"original": original, "aliases": aliases, "fields": {"port": 8000}})
            self.assertIn("error", result)
            self.assertEqual(self.path.read_bytes(), before)

    def test_clear_and_empty_config(self):
        result = self.call({"original": {"foo": "m"}, "aliases": {}, "fields": {}})
        self.assertEqual(result["aliases"], {})
        self.path.unlink()
        self.assertTrue(self.call()["model"])
        self.assertTrue(self.path.exists())


if __name__ == "__main__":
    unittest.main()
