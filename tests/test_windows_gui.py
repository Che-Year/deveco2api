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
        for button in (self.app.btn_copy_url, self.app.btn_copy_key, self.app.btn_copy_model):
            button.set_text("复制")
        if not self.app._logs_expanded:
            self.app._toggle_logs()
        self.app.var_pass_through_images.set(False)
        self.app.var_session_reuse.set(True)
        self.app.var_auto_map.set(True)
        self.app.var_auto_start.set(False)
        if self.app._model_menu is not None:
            try:
                self.app._model_menu.destroy()
            except tk.TclError:
                pass
            self.app._model_menu = None
        self.app._available_models = []
        self.app._model_dropdown_visible = False
        self.app.btn_model_dropdown.grid_forget()
        self.app._is_running = False
        self.app._is_starting = False
        self.app._set_badge("已停止", gui.COLORS["secondary"], gui.COLORS["gray_bg"])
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

    # ---- 新界面：macOS SwiftUI 风格控件交互 -------------------------------
    def _click(self, widget: tk.Misc, x: int = 5, y: int = 5) -> None:
        widget.event_generate("<Button-1>", x=x, y=y)
        widget.event_generate("<ButtonRelease-1>", x=x, y=y)
        self.pump()

    def test_new_visual_theme_is_applied(self) -> None:
        self.assertEqual(self.app.page.inner.cget("bg"), gui.COLORS["page_bg"])
        self.assertEqual(self.app._conn_card.body.cget("bg"), gui.COLORS["card_bg"])
        self.assertEqual(self.app._st_card.body.cget("bg"), gui.COLORS["card_bg"])
        # 卡片圆角背景已绘制
        self.assertGreaterEqual(len(self.app._conn_card.find_all()), 1)
        self.assertEqual(self.app.btn_login._style, "prominent")
        self.assertEqual(self.app.btn_save._style, "bordered")
        self.assertEqual(self.app.btn_refresh_models._style, "link")
        self.assertIsInstance(self.app.seg_protocol, gui.SegmentedControl)
        self.assertIsInstance(self.app.sw_power, gui.Switch)
        for checkbox in self.app._checkboxes:
            self.assertIsInstance(checkbox, gui.CheckBox)

    def test_segmented_control_click_switches_protocol(self) -> None:
        seg = self.app.seg_protocol
        self.pump()
        total_w, seg_w = seg._metrics()
        # 点击第二段（OpenAI）
        x = int(seg._pad if hasattr(seg, "_pad") else 0) + int(self.app._px(2) + seg_w * 1.5)
        self._click(seg, x=x, y=seg.winfo_height() // 2)
        self.assertEqual(self.app.var_protocol_mode.get(), "openai")
        self.assertTrue(self.app.var_base_url.get().endswith("/v1"))
        # 点击第一段（Anthropic）
        self._click(seg, x=int(self.app._px(2) + seg_w * 0.5), y=seg.winfo_height() // 2)
        self.assertEqual(self.app.var_protocol_mode.get(), "anthropic")
        self.assertFalse(self.app.var_base_url.get().endswith("/v1"))
        # 键盘方向键也可切换
        seg.event_generate("<KeyPress-Right>")
        self.pump()
        self.assertEqual(self.app.var_protocol_mode.get(), "openai")
        seg.event_generate("<KeyPress-Left>")
        self.pump()
        self.assertEqual(self.app.var_protocol_mode.get(), "anthropic")

    def test_button_click_invokes_command(self) -> None:
        copied: list[str] = []
        original_copy = self.app._copy
        self.app._copy = lambda value, btn: copied.append(value)
        try:
            self.app.btn_copy_url._command()
        finally:
            self.app._copy = original_copy
        self.assertEqual(copied, [self.app.var_base_url.get()])

        self.app.clear_log()
        self.app.append_log("to-be-cleared")
        self.pump()
        self._click(self.app.btn_clear_log)
        self.assertEqual(self.app.txt_log.get("1.0", tk.END).strip(), "")

        # 实时复制按钮：点击后剪贴板写入 Base URL，文字短暂变为“已复制”
        self._click(self.app.btn_copy_url)
        self.assertEqual(self.app.btn_copy_url._text, "已复制")
        self.assertEqual(self.root.clipboard_get(), self.app.var_base_url.get())
        self.app.btn_copy_url.set_text("复制")
        self.assertFalse(
            [p for p in self.layout_problems() if "UIButton" in p],
            "按钮文字切换后不应产生布局问题",
        )

    def test_checkbox_click_toggles_variable_and_runs_command(self) -> None:
        checkbox = self.app.cb_pass_through_images
        self.assertFalse(self.app.var_pass_through_images.get())
        self._click(checkbox)
        self.assertTrue(self.app.var_pass_through_images.get())
        self._click(checkbox)
        self.assertFalse(self.app.var_pass_through_images.get())
        # 空格键切换
        checkbox.event_generate("<KeyPress-space>")
        self.pump()
        self.assertTrue(self.app.var_pass_through_images.get())
        self.assertEqual(self.layout_problems(), [])

    def test_checkbox_command_runs_and_saves_prefs(self) -> None:
        checkbox = self.app.cb_auto_start
        self._click(checkbox)
        self.assertTrue(self.app.var_auto_start.get())
        prefs = json.loads(self.app.ui_prefs_path.read_text(encoding="utf-8"))
        self.assertTrue(prefs["auto_start"])
        self._click(checkbox)
        self.assertFalse(self.app.var_auto_start.get())
        prefs = json.loads(self.app.ui_prefs_path.read_text(encoding="utf-8"))
        self.assertFalse(prefs["auto_start"])

    def test_power_switch_toggles_server_and_badge(self) -> None:
        calls: list[str] = []
        original_start, original_stop = self.app.start_server, self.app.stop_server

        def fake_start() -> None:
            calls.append("start")
            self.app._is_running = True
            self.app._set_badge("运行中", gui.COLORS["green"], gui.COLORS["green_bg"])

        def fake_stop() -> None:
            calls.append("stop")
            self.app._is_running = False
            self.app._is_starting = False
            self.app._set_badge("已停止", gui.COLORS["secondary"], gui.COLORS["gray_bg"])

        self.app.start_server = fake_start
        self.app.stop_server = fake_stop
        try:
            switch = self.app.sw_power
            self.assertFalse(self.app.var_power.get())
            self._click(switch)
            self.assertEqual(calls, ["start"])
            self.assertTrue(self.app.var_power.get())
            self.assertEqual(self.app.var_status.get(), "运行中")
            self.assertEqual(self.app.badge._text, "运行中")
            self._click(switch)
            self.assertEqual(calls, ["start", "stop"])
            self.assertFalse(self.app.var_power.get())
            self.assertEqual(self.app.badge._text, "已停止")
        finally:
            self.app.start_server = original_start
            self.app.stop_server = original_stop
            self.app._is_running = False
            self.app._is_starting = False

    def test_line_edits_keep_entry_behavior(self) -> None:
        self.assertEqual(self.app.ed_url.entry.cget("state"), "readonly")
        self.assertEqual(self.app.ed_port.entry.cget("state"), "normal")
        self.assertEqual(self.app.ed_port.winfo_class(), "Canvas")
        # 端口输入框可编辑并同步到变量
        self.app.var_port.set("12345")
        self.pump()
        self.assertEqual(self.app.ed_port.entry.get(), "12345")
        self.app.var_port.set(str(self.app.config.server.port))
        self.pump()
        # 输入框始终被圆角外框完整包住
        for widget in (self.app.ed_url, self.app.ed_api_key, self.app.ed_model, self.app.ed_port):
            entry = widget.entry
            self.assertLessEqual(entry.winfo_x() + entry.winfo_width(), widget.winfo_width())
            self.assertLessEqual(entry.winfo_y() + entry.winfo_height(), widget.winfo_height())

    def test_log_section_can_collapse_and_expand(self) -> None:
        self.assertTrue(self.app.log_view.winfo_ismapped())
        expanded_h = self.app.page.inner.winfo_reqheight()
        self.app._toggle_logs()
        self.pump()
        self.assertFalse(self.app.log_view.winfo_ismapped())
        collapsed_h = self.app.page.inner.winfo_reqheight()
        self.assertLess(collapsed_h, expanded_h)
        self.assertEqual(self.layout_problems(), [])
        self.app._toggle_logs()
        self.pump()
        self.assertTrue(self.app.log_view.winfo_ismapped())
        self.assertGreaterEqual(self.app.page.inner.winfo_reqheight(), expanded_h)
        self.assertEqual(self.layout_problems(), [])

    def test_models_refresh_shows_dropdown_menu(self) -> None:
        self.assertFalse(self.app.btn_model_dropdown.winfo_ismapped())
        self.app._on_models_loaded(["deepseek-v4", "glm-5"], "")
        self.pump()
        self.assertTrue(self.app.btn_model_dropdown.winfo_ismapped())
        self.assertIsNotNone(self.app._model_menu)
        menu = self.app._model_menu
        self.assertEqual(menu.entrycget(0, "label"), "deepseek-v4")
        self.assertEqual(menu.entrycget(1, "label"), "glm-5")
        menu.invoke(1)
        self.pump()
        self.assertEqual(self.app.var_model.get(), "glm-5")
        self.assertEqual(self.app.ed_model.entry.get(), "glm-5")
        self.assertEqual(self.layout_problems(), [])

    def test_login_button_busy_state_disables_and_restores(self) -> None:
        self.assertTrue(self.app.btn_login.enabled)
        self.app.btn_login.set_enabled(False)
        self.app.btn_login.set_text("登录中...")
        self.assertFalse(self.app.btn_login.enabled)
        self.assertFalse(
            [p for p in self.layout_problems() if "squeezed" in p],
            "登录中状态不应压扁按钮",
        )
        self.app.btn_login.set_enabled(True)
        self.app._refresh_account_label()
        self.assertIn(self.app.btn_login._text, ("登录华为账号", "重新登录"))
        self.assertTrue(self.app.btn_login.enabled)


if __name__ == "__main__":
    unittest.main()
