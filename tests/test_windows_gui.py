# -*- coding: utf-8 -*-
"""Windows 桌面端布局与滚轮回归测试。

运行方式（仅用标准库 unittest，需要有可用桌面会话创建真实 Tk 窗口）：

    .venv\\Scripts\\python.exe -m unittest tests.test_windows_gui -v
    # 本机装了 pytest 时也可：python -m pytest tests/test_windows_gui.py -q
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import sys
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
for path in (str(ROOT), str(ROOT / "windows")):
    if path not in sys.path:
        sys.path.insert(0, path)

if sys.platform == "win32":
    try:
        # 与 deveco2api_gui.main() 一致：必须在创建第一个 Tk 之前声明 DPI 感知。
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

import deveco2api_gui as gui  # noqa: E402


class _FakeFont:
    """每个字符固定宽 10px 的测试字体。"""

    def measure(self, text: str) -> int:
        return len(text) * 10


class GeometryHelperTests(unittest.TestCase):
    def test_geometry_scales_with_dpi(self) -> None:
        # 96 DPI / 1920x1040 工作区
        w, h, x, y, min_w, min_h = gui._compute_window_geometry(1920, 1040, 1.0)
        self.assertEqual((w, h), (600, 700))
        self.assertEqual((min_w, min_h), (320, 360))
        self.assertEqual((x, y), (660, 170))

        # 150% 缩放：窗口和最小尺寸都必须按物理像素放大
        w, h, x, y, min_w, min_h = gui._compute_window_geometry(2560, 1528, 1.5)
        self.assertEqual((w, h), (900, 1050))
        self.assertEqual((min_w, min_h), (480, 540))
        self.assertGreaterEqual(w, min_w)
        self.assertLessEqual(w, 2560)
        self.assertLessEqual(h, 1528 - 96)

        # 200% 缩放：逻辑初始高度 700 对应 1400 物理像素，但受工作区高度限制
        w, h, x, y, min_w, min_h = gui._compute_window_geometry(2560, 1520, 2.0)
        self.assertEqual(w, 1200)
        self.assertEqual(h, 1392)
        self.assertEqual((min_w, min_h), (640, 720))
        self.assertLessEqual(h, 1520 - 128)

    def test_small_work_area_clamps_to_available_space(self) -> None:
        w, h, x, y, min_w, min_h = gui._compute_window_geometry(1366, 728, 1.0)
        self.assertEqual(w, 600)
        self.assertEqual(h, 664)
        self.assertLessEqual(w, 1366)
        self.assertLessEqual(h, 728)
        self.assertGreaterEqual(x, 0)
        self.assertGreaterEqual(y, 0)

    def test_content_height_expands_initial_window_but_respects_cap(self) -> None:
        w, h, x, y, _, _ = gui._compute_window_geometry(1920, 1040, 1.0, content_height=860)
        self.assertEqual((w, h), (600, 860))
        self.assertLessEqual(h, 1040 - 64)

        w, h, x, y, _, _ = gui._compute_window_geometry(1920, 1040, 1.0, content_height=5000)
        self.assertEqual(h, 1040 - 64)

    def test_minimum_window_is_allowed_on_tiny_work_area(self) -> None:
        w, h, x, y, min_w, min_h = gui._compute_window_geometry(400, 400, 1.0)
        self.assertEqual((w, h), (368, 360))  # 宽度受工作区减左右留白限制
        self.assertGreaterEqual(w, min_w - 48)  # 小屏极端情况允许贴近工作区留白
        self.assertGreaterEqual(h, min_h)

    def test_wrap_text_respects_width_and_keeps_long_tokens(self) -> None:
        text = "自动映射 claude-* 模型名到默认模型"
        wrapped = gui._wrap_text_to_width(text, _FakeFont(), 100)
        self.assertTrue(all(len(line) <= 10 for line in wrapped.split("\n")))
        self.assertIn("claude-*", wrapped.replace("\n", ""))
        # 空格被保留在行内（不能把英文单词连成一团）
        self.assertIn(" ", wrapped)

    def test_wrap_text_short_text_is_unchanged(self) -> None:
        self.assertEqual(gui._wrap_text_to_width("监听端口", _FakeFont(), 500), "监听端口")


class WindowsGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._old_appdata = os.environ.get("APPDATA")
        cls._temp_appdata = tempfile.mkdtemp(prefix="deveco2api-gui-test-")
        os.environ["APPDATA"] = cls._temp_appdata
        cfg_dir = Path(cls._temp_appdata) / gui.APP_NAME
        cfg_dir.mkdir(parents=True, exist_ok=True)
        (cfg_dir / "ui_prefs.json").write_text(
            json.dumps({"auto_start": False, "protocol_mode": "anthropic"}),
            encoding="utf-8",
        )
        # Tk 在同一进程里反复创建、销毁解释器时，Windows 上偶发出现
        # "invalid command name tcl_findLibrary"；因此整个测试类只创建一个根窗口，
        # setUp 只重置状态和几何尺寸。不要在这里之前另建临时 Tk 来探测显示环境。
        try:
            cls.root = tk.Tk()
        except tk.TclError as exc:
            if cls._old_appdata is None:
                os.environ.pop("APPDATA", None)
            else:
                os.environ["APPDATA"] = cls._old_appdata
            shutil.rmtree(cls._temp_appdata, ignore_errors=True)
            raise unittest.SkipTest(f"需要可用的桌面显示会话才能创建 Tk 窗口: {exc}") from exc
        cls.app = gui.DevEco2APIWindow(cls.root)
        cls.root.update_idletasks()
        cls.root.update()
        cls._initial_geometry = (
            f"{cls.root.winfo_width()}x{cls.root.winfo_height()}"
            f"+{cls.root.winfo_x()}+{cls.root.winfo_y()}"
        )
        cls._min_size = cls.root.minsize()

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.root.destroy()
        except tk.TclError:
            pass
        if cls._old_appdata is None:
            os.environ.pop("APPDATA", None)
        else:
            os.environ["APPDATA"] = cls._old_appdata
        shutil.rmtree(cls._temp_appdata, ignore_errors=True)

    def setUp(self) -> None:
        self.root = type(self).root
        self.app = type(self).app
        self.app.__dict__.pop("_pointer_is_over_log", None)
        self.app._wheel_accum = 0
        self.root.minsize(*type(self)._min_size)
        self.root.geometry(type(self)._initial_geometry)
        if self.app.var_protocol_mode.get() != "anthropic":
            self.app.var_protocol_mode.set("anthropic")
            self.app._on_protocol_mode_change()
        self.app.clear_log()
        self.app.page.canvas.yview_moveto(0.0)
        self.app.txt_log.yview_moveto(0.0)
        self.pump()

    def tearDown(self) -> None:
        self.pump(1)

    # ---- helpers --------------------------------------------------------
    def pump(self, times: int = 3) -> None:
        for _ in range(times):
            self.root.update_idletasks()
            self.root.update()

    def resize_to_min(self) -> tuple[int, int]:
        min_w, min_h = self.root.minsize()
        self.root.geometry(f"{min_w}x{min_h}")
        self.pump()
        return min_w, min_h

    def layout_problems(self) -> list[str]:
        """返回内容区里的裁切/压扁问题（纵向滚动出视口不算问题）。"""
        problems: list[str] = []
        page = self.app.page
        canvas = page.canvas
        left = canvas.winfo_rootx()
        right = left + canvas.winfo_width()
        inner = page.inner
        if inner.winfo_height() + 1 < inner.winfo_reqheight():
            problems.append(
                f"inner squeezed: actual={inner.winfo_height()} req={inner.winfo_reqheight()}"
            )
        outer = self.app.outer
        if outer.winfo_width() + 1 < outer.winfo_reqwidth() or outer.winfo_height() + 1 < outer.winfo_reqheight():
            problems.append(
                "outer squeezed: "
                f"actual={outer.winfo_width()}x{outer.winfo_height()} "
                f"req={outer.winfo_reqwidth()}x{outer.winfo_reqheight()}"
            )

        def walk(parent: tk.Misc) -> None:
            pw, ph = parent.winfo_width(), parent.winfo_height()
            for child in parent.winfo_children():
                if not child.winfo_ismapped():
                    continue
                x, y = child.winfo_x(), child.winfo_y()
                cw, ch = child.winfo_width(), child.winfo_height()
                cls_name = child.winfo_class()
                try:
                    label = str(child.cget("text"))[:24]
                except Exception:
                    label = ""
                if cw >= 2 and ch >= 2 and (x < -1 or y < -1 or x + cw > pw + 1 or y + ch > ph + 1):
                    problems.append(
                        f"outside parent: {cls_name} {label!r} x={x} y={y} w={cw} h={ch} parent={pw}x{ph}"
                    )
                rw, rh = child.winfo_reqwidth(), child.winfo_reqheight()
                if cw >= 2 and ch >= 2 and (cw + 1 < rw or ch + 1 < rh):
                    problems.append(
                        f"squeezed: {cls_name} {label!r} actual={cw}x{ch} req={rw}x{rh}"
                    )
                rx = child.winfo_rootx()
                if cw >= 2 and (rx < left - 1 or rx + cw > right + 1):
                    problems.append(
                        f"outside viewport: {cls_name} {label!r} x={rx} w={cw} viewport=[{left},{right}]"
                    )
                walk(child)

        walk(outer)
        return problems

    # ---- tests ----------------------------------------------------------
    def test_initial_window_shows_full_page_without_overflow(self) -> None:
        self.assertGreaterEqual(self.app.ui_scale, 1.0)
        min_w, min_h = self.root.minsize()
        expected_w = max(min_w, round(gui.MIN_WINDOW_WIDTH * self.app.ui_scale))
        self.assertEqual(min_w, expected_w)
        self.assertGreaterEqual(min_h, round(gui.MIN_WINDOW_HEIGHT * self.app.ui_scale))
        self.assertEqual(self.layout_problems(), [])
        # 当前测试环境屏幕足够高时，初始窗口应按内容自然高度展示整页
        if self.app.page.inner.winfo_reqheight() <= self.root.winfo_screenheight() - 100:
            top, bottom = self.app.page.canvas.yview()
            self.assertAlmostEqual(top, 0.0, places=3)
            self.assertAlmostEqual(bottom, 1.0, places=3)

    def test_small_window_is_scrollable_not_clipped(self) -> None:
        min_w, min_h = self.resize_to_min()
        self.assertEqual((self.root.winfo_width(), self.root.winfo_height()), (min_w, min_h))
        self.assertEqual(self.layout_problems(), [])
        page = self.app.page
        self.assertGreater(page.inner.winfo_height(), page.canvas.winfo_height())
        top, bottom = page.canvas.yview()
        self.assertAlmostEqual(top, 0.0, places=3)
        self.assertLess(bottom, 1.0)
        # 滚动区域高度必须覆盖完整内容，不能把底部日志裁掉
        region = page.canvas.cget("scrollregion").split()
        self.assertGreaterEqual(float(region[3]), page.inner.winfo_height() - 1)
        self.assertTrue(page.canvas.yview() != (0.0, 1.0))
        self.assertIsNotNone(self.app.txt_log.winfo_ismapped())

    def test_all_widths_avoid_horizontal_clipping(self) -> None:
        min_w, min_h = self.root.minsize()
        scale = self.app.ui_scale
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        widths = {
            min_w,
            min_w + 24,
            int(430 * scale) - 8,
            int(430 * scale) + 8,
            int(430 * scale) + 40,
            int(520 * scale) - 8,
            int(520 * scale) + 8,
            int(520 * scale) + 40,
            int(600 * scale),
            min(int(900 * scale), screen_w - 2),
        }
        for width in sorted(widths):
            width = max(min_w, width)
            height = max(min_h, min(int(700 * scale), screen_h - 80))
            with self.subTest(width=width, height=height):
                self.root.geometry(f"{width}x{height}")
                self.pump()
                self.assertEqual(self.layout_problems(), [])
                top, bottom = self.app.page.canvas.yview()
                self.assertAlmostEqual(top, 0.0, places=3)
                if self.app.page.inner.winfo_height() > self.app.page.canvas.winfo_height() + 2:
                    self.assertLess(bottom, 1.0)
                else:
                    self.assertAlmostEqual(bottom, 1.0, places=3)

    def test_mousewheel_scrolls_page_from_non_log_controls(self) -> None:
        self.resize_to_min()
        self.app._pointer_is_over_log = lambda: False
        self.app._wheel_accum = 0
        page = self.app.page
        before = page.canvas.yview()[0]
        self.app._subtitle.event_generate("<MouseWheel>", delta=-120)
        self.pump()
        after = page.canvas.yview()[0]
        self.assertGreater(after, before)

        self.app._subtitle.event_generate("<MouseWheel>", delta=120)
        self.pump()
        self.assertLess(page.canvas.yview()[0], after)

        # 小步长（高精度触摸板）累积到 120 才滚动一格
        self.app._wheel_accum = 0
        page.canvas.yview_moveto(0.0)
        self.pump()
        start = page.canvas.yview()[0]
        self.app._on_mousewheel(SimpleNamespace(delta=-60))
        self.pump()
        self.assertEqual(page.canvas.yview()[0], start)
        self.app._on_mousewheel(SimpleNamespace(delta=-60))
        self.pump()
        self.assertGreater(page.canvas.yview()[0], start)

        # 滚到两端后继续滚动应被夹紧，不报错
        self.app._wheel_scroll(500, over_log=False)
        self.pump()
        self.assertAlmostEqual(page.canvas.yview()[1], 1.0, places=3)
        end_top = page.canvas.yview()[0]
        self.app._wheel_scroll(3, over_log=False)
        self.pump()
        self.assertAlmostEqual(page.canvas.yview()[0], end_top, places=4)
        self.app._wheel_scroll(-500, over_log=False)
        self.pump()
        self.assertAlmostEqual(page.canvas.yview()[0], 0.0, places=3)
        self.app._wheel_scroll(-3, over_log=False)
        self.pump()
        self.assertAlmostEqual(page.canvas.yview()[0], 0.0, places=3)

    def test_wheel_on_log_scrolls_log_then_chains_to_page(self) -> None:
        self.resize_to_min()
        for i in range(90):
            self.app.append_log(f"[test] 第 {i:02d} 行：日志区滚轮边界衔接测试 " + "x" * 40)
        self.pump()
        log = self.app.txt_log
        page = self.app.page

        # 日志被 see(END) 定位在底部；向上滚先滚日志，整页不动
        page.canvas.yview_moveto(0.0)
        log.yview_moveto(1.0)
        self.pump()
        page_before = page.canvas.yview()[0]
        log_before = log.yview()
        self.app._wheel_scroll(-3, over_log=True)
        self.pump()
        self.assertLess(log.yview()[0], log_before[0])
        self.assertAlmostEqual(page.canvas.yview()[0], page_before, places=5)

        # 日志在底部时继续向下滚：日志不动，整页向下滚动
        log.yview_moveto(1.0)
        page.canvas.yview_moveto(0.0)
        self.pump()
        self.app._wheel_scroll(3, over_log=True)
        self.pump()
        self.assertGreater(page.canvas.yview()[0], 0.0)
        self.assertAlmostEqual(log.yview()[1], 1.0, places=3)

        # 鼠标不在日志上时滚轮只滚整页，不改变日志位置
        log.yview_moveto(0.5)
        page.canvas.yview_moveto(0.0)
        self.pump()
        log_before = log.yview()
        self.app._wheel_scroll(3, over_log=False)
        self.pump()
        self.assertEqual(log.yview(), log_before)
        self.assertGreater(page.canvas.yview()[0], 0.0)

    def test_existing_log_actions_still_work(self) -> None:
        self.app.append_log("hello-log")
        self.pump()
        text = self.app.txt_log.get("1.0", tk.END)
        self.assertIn("hello-log", text)
        self.app.clear_log()
        self.assertEqual(self.app.txt_log.get("1.0", tk.END).strip(), "")

    def test_protocol_mode_still_updates_url_and_hint(self) -> None:
        self.app.var_protocol_mode.set("openai")
        self.app._on_protocol_mode_change()
        self.pump()
        self.assertTrue(self.app.var_base_url.get().endswith("/v1"))
        self.assertIn("/v1", self.app.var_protocol_hint.get())
        self.assertEqual(self.layout_problems(), [])
        self.app.var_protocol_mode.set("anthropic")
        self.app._on_protocol_mode_change()
        self.assertFalse(self.app.var_base_url.get().endswith("/v1"))


if __name__ == "__main__":
    unittest.main()
