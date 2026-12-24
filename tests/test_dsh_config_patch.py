# -*- coding: utf-8 -*-
"""DSH 配置修复脚本（scripts/configure_dsh_image_input.py）的离线测试。"""

from __future__ import annotations

import importlib.util
import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_module():
    path = ROOT / "scripts" / "configure_dsh_image_input.py"
    spec = importlib.util.spec_from_file_location("configure_dsh_image_input", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class DshConfigPatchTests(unittest.TestCase):
    FIXTURE = """- id: llm-pi-ai
  config:
    providers:
      other:
        apiKeyEnv: OTHER_KEY
        api: openai-completions
        baseURL: https://example.com/v1
        models:
          - id: other-vision
            name: Other Vision
        defaultInput: [text, image]
      deveco:
        apiKeyEnv: DEVECO_API_KEY
        api: openai-completions
        baseURL: http://127.0.0.1:10102/v1
        models:
          - id: DeepSeek-V4.1-Flash-1017
            name: DeepSeek-V4.1-Flash-1017
            contextWindow: 1048576
            maxTokens: 131072
          - id: Qwen3_5_397B_A17B_w8a8_single
            name: Qwen3_5_397B_A17B_w8a8_single
            contextWindow: 32768
            maxTokens: 8192
      after:
        apiKeyEnv: AFTER_KEY
        baseURL: http://127.0.0.1:9999/v1
        models:
          - id: kept-as-is
"""

    def setUp(self) -> None:
        self.mod = _load_module()

    def test_patch_adds_default_input_and_model_input_only_for_deveco(self) -> None:
        patched, added = self.mod.patch_dsh_text(self.FIXTURE)
        self.assertEqual(added, 2)
        lines = patched.splitlines()
        # defaultInput 在 devco baseURL 之后
        idx = lines.index("        baseURL: http://127.0.0.1:10102/v1")
        self.assertEqual(lines[idx + 1].strip(), "defaultInput: [text, image]")
        # 两个模型各补上 input
        self.assertEqual(patched.count("            input: [text, image]"), 2)
        # 其他 provider 不受影响
        self.assertIn("        defaultInput: [text, image]\n      deveco:", self.FIXTURE)  # 原 fixture 中 other 本来就有
        self.assertNotIn("      after:\n        apiKeyEnv: AFTER_KEY\n        baseURL: http://127.0.0.1:9999/v1\n        defaultInput", patched)
        self.assertNotIn("input: [text, image]", patched.split("      after:")[1])
        self.assertIn("          - id: other-vision\n            name: Other Vision\n", patched)

    def test_patch_is_idempotent(self) -> None:
        once, _ = self.mod.patch_dsh_text(self.FIXTURE)
        twice, added = self.mod.patch_dsh_text(once)
        self.assertEqual(added, 0)
        self.assertEqual(once, twice)

    def test_missing_deveco_provider_raises(self) -> None:
        with self.assertRaises(ValueError):
            self.mod.patch_dsh_text("- id: x\n  config:\n    providers: {}\n")

    def test_cli_dry_run_reports_changes_and_does_not_write(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "cordis.patch.yml"
            p.write_text(self.FIXTURE, encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = self.mod.main(["--config", str(p), "--dry-run"])
            self.assertEqual(code, 2, out.getvalue() + err.getvalue())
            self.assertIn("[需要修改]", out.getvalue())
            self.assertEqual(p.read_text(encoding="utf-8"), self.FIXTURE)
            self.assertEqual(list(Path(td).glob("*.bak-deveco-vision-*")), [])

            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = self.mod.main(["--config", str(p)])
            self.assertEqual(code, 0, out.getvalue() + err.getvalue())
            self.assertIn("[已修复]", out.getvalue())
            self.assertEqual(len(list(Path(td).glob("*.bak-deveco-vision-*"))), 1)

            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = self.mod.main(["--config", str(p), "--dry-run"])
            self.assertEqual(code, 0, out.getvalue() + err.getvalue())
            self.assertIn("[已是最新]", out.getvalue())


if __name__ == "__main__":
    unittest.main()
