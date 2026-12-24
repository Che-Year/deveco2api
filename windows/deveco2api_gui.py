#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DevEco2API Windows 桌面端（基于标准库 Tkinter，支持 PyInstaller 单文件打包）。

功能与视觉对齐 macOS SwiftUI 版：
- 浅灰分组背景 + 白色圆角卡片 + 蓝色强调色的现代界面（windows/ui_widgets.py 自绘控件）
- 卡片外的小节标题（图标 + 标题）：ccswitch 连接信息 / 华为账号 / 代理设置 / 运行日志
- 右上角大号开关控制服务启停，标题旁是圆点 + 文字的状态胶囊
- 分段式「兼容协议」选择器、macOS 风格复选框与开关、圆角输入框、bordered / borderedProminent / link 按钮
- 小窗口整页滚轮滚动、窄窗口自动重排、高 DPI 自适应；日志区可折叠，滚轮到达边界后衔接整页
"""

from __future__ import annotations

import json
import logging
import os
import random
import string
import sys
import threading
import tkinter as tk
import urllib.error
import urllib.request
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable, Optional

# 让源码直接运行与 PyInstaller frozen 都能找到 deveco2api 包
if not getattr(sys, "frozen", False):
    ROOT_DIR = Path(__file__).resolve().parent.parent
    if str(ROOT_DIR) not in sys.path:
        sys.path.insert(0, str(ROOT_DIR))

import uvicorn

from deveco2api.auth import login_interactive, save_login_result
from deveco2api.config import Config, load_config, save_config
from deveco2api.logger import setup_logger
from deveco2api.proxy import create_app

try:
    from ui_widgets import (
        COLORS,
        Card,
        CheckBox,
        LineEdit,
        LogView,
        SegmentedControl,
        StatusBadge,
        Switch,
        Theme,
        UIButton,
        wrap_text_to_width as _wrap_text_to_width,
    )
except ImportError:  # 作为包导入（from windows.deveco2api_gui import ...）时
    from windows.ui_widgets import (  # type: ignore[no-redef]
        COLORS,
        Card,
        CheckBox,
        LineEdit,
        LogView,
        SegmentedControl,
        StatusBadge,
        Switch,
        Theme,
        UIButton,
        wrap_text_to_width as _wrap_text_to_width,
    )

APP_NAME = "DevEco2API"
REG_RUN_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"

# 以 96 DPI 为基准的逻辑尺寸。界面代码里的“px”都是逻辑像素，构建控件时统一乘以
# ui_scale 转成物理像素，避免高 DPI 下字体已放大、窗口和控件却仍按 560x680 物理像素
# 创建，导致右侧内容被裁掉。
MIN_WINDOW_WIDTH = 320
MIN_WINDOW_HEIGHT = 360
INITIAL_WINDOW_WIDTH = 600
INITIAL_WINDOW_HEIGHT = 700
WHEEL_LINES_PER_NOTCH = 3


def _detect_ui_scale(root: tk.Misc) -> float:
    """返回相对 96 DPI 的显示缩放倍率（例如 200% 缩放返回 2.0）。"""
    try:
        dpi = float(root.winfo_fpixels("1i"))
        return max(1.0, round(dpi / 96.0, 4))
    except (tk.TclError, ValueError, ZeroDivisionError):
        return 1.0


def _compute_window_geometry(
    work_width: int,
    work_height: int,
    scale: float,
    *,
    initial_width: int = INITIAL_WINDOW_WIDTH,
    initial_height: int = INITIAL_WINDOW_HEIGHT,
    content_height: Optional[int] = None,
) -> tuple[int, int, int, int, int, int]:
    """按缩放倍率计算初始窗口大小、位置和最小尺寸（单位：物理像素）。

    返回 (width, height, x, y, min_width, min_height)。所有参数与结果都相对于
    工作区左上角；调用方负责加上工作区原点。
    """
    scale = max(1.0, float(scale))

    def px(value: int) -> int:
        return max(1, int(round(value * scale)))

    min_w, min_h = px(MIN_WINDOW_WIDTH), px(MIN_WINDOW_HEIGHT)
    # 左右各留 16 逻辑像素、上下留 32 逻辑像素，避免窗口超出工作区/被任务栏遮住。
    max_w = max(min_w, work_width - px(32))
    max_h = max(min_h, work_height - px(64))
    width = max(min_w, min(px(initial_width), max_w))
    desired_h = max(px(initial_height), int(content_height or 0))
    height = max(min_h, min(desired_h, max_h))
    x = max(0, (work_width - width) // 2)
    y = max(0, (work_height - height) // 2)
    return width, height, x, y, min_w, min_h


def _get_work_area(root: tk.Misc) -> tuple[int, int, int, int]:
    """返回主屏工作区 (left, top, width, height)，Windows 下会排除任务栏。"""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            rect = wintypes.RECT()
            # SPI_GETWORKAREA = 0x0030
            if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
                width = int(rect.right - rect.left)
                height = int(rect.bottom - rect.top)
                if width > 0 and height > 0:
                    return int(rect.left), int(rect.top), width, height
        except Exception:
            pass
    return 0, 0, int(root.winfo_screenwidth()), int(root.winfo_screenheight())


class _ScrollablePage(tk.Frame):
    """整页垂直滚动容器。

    - Canvas 内的内容宽度始终等于视口宽度：窗口变窄时控件跟着收缩/重新排版，
      不会出现右侧内容超出窗口却无法滚动查看的情况。
    - 内容比视口高时，鼠标滚轮（由 DevEco2APIWindow 统一分发）可滚动整页。
    - 内容比视口矮时（窗口拉高），内层 Frame 至少撑满视口，日志区可继续扩展。
    """

    def __init__(
        self,
        master: tk.Misc,
        *,
        background: str,
        wheel_increment: int,
        on_resize: Optional[Callable[[int], None]] = None,
    ) -> None:
        super().__init__(master)
        self._on_resize = on_resize
        self._win_height = -1
        self._refresh_pending = False

        self.canvas = tk.Canvas(
            self,
            highlightthickness=0,
            borderwidth=0,
            background=background,
            yscrollincrement=max(1, int(wheel_increment)),
        )
        self.scrollbar = ttk.Scrollbar(self, orient=tk.VERTICAL, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.scrollbar.grid(row=0, column=1, sticky="ns")

        self.inner = tk.Frame(self.canvas, bg=background)
        self.window_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", self._on_inner_configure, add="+")
        self.canvas.bind("<Configure>", self._on_canvas_configure, add="+")

    # ---- 尺寸同步 -------------------------------------------------------
    def _on_canvas_configure(self, event: tk.Event) -> None:
        self.canvas.itemconfigure(self.window_id, width=max(1, int(event.width)))
        self._reconcile_height()
        if self._on_resize is not None:
            self._on_resize(int(event.width))
        self.schedule_refresh()

    def _on_inner_configure(self, _event: Optional[tk.Event] = None) -> None:
        self._reconcile_height()

    def _reconcile_height(self) -> None:
        """让内层 Frame 至少和视口一样高，但绝不压缩它的自然高度。"""
        try:
            if not self.canvas.winfo_exists():
                return
            required_h = int(self.inner.winfo_reqheight())
            viewport_h = max(1, int(self.canvas.winfo_height()))
            target_h = max(required_h, viewport_h)
            if target_h != self._win_height:
                self._win_height = target_h
                self.canvas.itemconfigure(self.window_id, height=target_h)
            region_w = max(1, int(self.canvas.winfo_width()))
            region_h = max(target_h, int(self.inner.winfo_height()), 1)
            self.canvas.configure(scrollregion=(0, 0, region_w, region_h))
        except tk.TclError:
            pass

    def schedule_refresh(self) -> None:
        """布局/换行变化后，等 Tk 重新计算完 requested size 再刷新滚动区。"""
        if self._refresh_pending:
            return
        self._refresh_pending = True

        def _run() -> None:
            # 换行/重新 grid 之后，子控件的 requested size 要等 Tk 的下一次几何计算
            # 才会更新；直接在此前读取会把旧高度当成最终高度，导致底部日志区被裁掉。
            try:
                self.update_idletasks()
                self._reconcile_height()
            except tk.TclError:
                pass
            finally:
                self._refresh_pending = False

        try:
            self.after_idle(_run)
        except tk.TclError:
            self._refresh_pending = False

    def refresh_now(self) -> None:
        """同步刷新一次滚动区域（初始化窗口尺寸时使用）。"""
        try:
            self.update_idletasks()
            self._reconcile_height()
        except tk.TclError:
            pass



class _NullStream:
    """PyInstaller --windowed 模式下 sys.stdout/sys.stderr 为 None，避免 uvicorn/logging 调用 isatty() 崩溃。"""

    def write(self, s: str) -> int:
        return len(s) if s else 0

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False


if sys.stdout is None:
    sys.stdout = _NullStream()  # type: ignore[assignment]
if sys.stderr is None:
    sys.stderr = _NullStream()  # type: ignore[assignment]


def _get_config_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path.home() / ".config" / APP_NAME


def _get_resource_path(filename: str) -> Optional[Path]:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        p = Path(sys._MEIPASS) / filename  # type: ignore[attr-defined]
        if p.exists():
            return p
    local = Path(__file__).resolve().parent / filename
    return local if local.exists() else None


def _is_launch_at_login_enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg  # type: ignore[import-not-found]

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN_PATH, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, APP_NAME)
            return True
    except OSError:
        return False


def _set_launch_at_login(enabled: bool) -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, "当前非 Windows 系统，仅在 Windows 上写入注册表自启项"
    import winreg  # type: ignore[import-not-found]

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                if getattr(sys, "frozen", False):
                    cmd = f'"{sys.executable}"'
                else:
                    script = Path(__file__).resolve()
                    cmd = f'"{sys.executable}" "{script}"'
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, cmd)
                return True, f"已开启开机自启: {cmd}"
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
                return True, "已关闭开机自启"
    except OSError as e:
        return False, f"操作注册表失败: {e}"


class _TkLogHandler(logging.Handler):
    def __init__(self, emit_fn):
        super().__init__()
        self._emit_fn = emit_fn
        self.setFormatter(logging.Formatter("[%(asctime)s][%(levelname)s] %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._emit_fn(self.format(record))
        except Exception:
            pass


class DevEco2APIWindow:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("DevEco2API — Anthropic & OpenAI 本地网关")
        self.ui_scale = _detect_ui_scale(root)
        self.theme = Theme(root, self.ui_scale)
        self._mode_stacked: Optional[bool] = None
        self._acc_stacked: Optional[bool] = None
        self._wheel_accum = 0
        self._last_viewport_width = 0

        ico = _get_resource_path("AppIcon.ico")
        if ico and sys.platform == "win32":
            try:
                self.root.iconbitmap(str(ico))
            except Exception:
                pass

        self.config_dir = _get_config_dir()
        self.config_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.config_dir / "config.toml"
        self.ui_prefs_path = self.config_dir / "ui_prefs.json"

        self.config = self._load_or_init_config()
        prefs = self._load_ui_prefs()
        self.auto_start = bool(prefs.get("auto_start", True))
        self.protocol_mode = str(prefs.get("protocol_mode", "anthropic"))
        if self.protocol_mode not in ("anthropic", "openai"):
            self.protocol_mode = "anthropic"

        self._uvicorn_server: Optional[uvicorn.Server] = None
        self._server_thread: Optional[threading.Thread] = None
        self._is_running = False
        self._is_starting = False
        self._is_logging_in = False
        self._available_models: list[str] = []

        # Tk variables
        self.var_status = tk.StringVar(value="已停止")
        self.var_power = tk.BooleanVar(value=False)
        self.var_protocol_mode = tk.StringVar(value=self.protocol_mode)
        self.var_base_url = tk.StringVar(value=self._display_base_url())
        self.var_url_label = tk.StringVar(value=self._url_label_text())
        self.var_protocol_hint = tk.StringVar(value=self._protocol_hint_text())
        self.var_api_key = tk.StringVar(value=self.config.server.api_key)
        self.var_model = tk.StringVar(value=self.config.deveco.model)
        self.var_port = tk.StringVar(value=str(self.config.server.port))
        self.var_session_reuse = tk.BooleanVar(value=bool(self.config.deveco.session_reuse))
        self.var_auto_map = tk.BooleanVar(value=bool(self.config.deveco.auto_map_claude_models))
        self.var_pass_through_images = tk.BooleanVar(value=bool(self.config.deveco.pass_through_images))
        self.var_auto_start = tk.BooleanVar(value=self.auto_start)
        self.var_launch_at_login = tk.BooleanVar(value=_is_launch_at_login_enabled())
        self.var_account = tk.StringVar()
        self.var_req_count = tk.StringVar(value="")

        self._setup_styles()
        self._build_ui()
        self._init_window_geometry()
        self._attach_log_handler()
        self._refresh_account_label()

        self.append_log(f"工作配置: {self.config_path}")
        if self.auto_start:
            self.start_server()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(3000, self._poll_status)

    def _base_url(self) -> str:
        host = (self.config.server.host or "127.0.0.1").strip()
        port = str(self.config.server.port or 10102).strip()
        return f"http://{host}:{port}"

    def _display_base_url(self) -> str:
        mode = self.var_protocol_mode.get() if hasattr(self, "var_protocol_mode") else self.protocol_mode
        return f"{self._base_url()}/v1" if mode == "openai" else self._base_url()

    def _url_label_text(self) -> str:
        mode = self.var_protocol_mode.get() if hasattr(self, "var_protocol_mode") else self.protocol_mode
        if mode == "openai":
            return "请求地址 / Base URL（OpenAI 模式已自动补 /v1）"
        return "请求地址 / Base URL（Anthropic 模式，粘贴到 ccswitch）"

    def _protocol_hint_text(self) -> str:
        mode = self.var_protocol_mode.get() if hasattr(self, "var_protocol_mode") else self.protocol_mode
        if mode == "openai":
            return "提示：OpenAI 模式已自动补上 /v1，客户端会请求 /v1/chat/completions。"
        return "提示：Anthropic 模式不带 /v1，Claude Code / ccswitch 会自动请求 /v1/messages。"

    def _on_protocol_mode_change(self) -> None:
        self.protocol_mode = self.var_protocol_mode.get()
        self.var_base_url.set(self._display_base_url())
        self.var_url_label.set(self._url_label_text())
        self.var_protocol_hint.set(self._protocol_hint_text())
        self._save_ui_prefs()
        self.page.schedule_refresh()

    def _load_or_init_config(self) -> Config:
        if not self.config_path.exists():
            cfg = Config()
            save_config(cfg, self.config_path)
            return cfg
        return load_config(self.config_path)

    def _load_ui_prefs(self) -> dict:
        try:
            if self.ui_prefs_path.exists():
                data = json.loads(self.ui_prefs_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
        return {}

    def _save_ui_prefs(self) -> None:
        try:
            self.ui_prefs_path.write_text(
                json.dumps(
                    {
                        "auto_start": bool(self.var_auto_start.get()),
                        "protocol_mode": self.var_protocol_mode.get(),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _save_auto_start(self) -> None:
        self._save_ui_prefs()

    def _setup_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        page_bg = COLORS["page_bg"]
        card_bg = COLORS["card_bg"]
        for name, trough, thumb, active in (
            ("Slim.Vertical.TScrollbar", page_bg, "#C7C7CC", "#AEAEB2"),
            ("SlimLog.Vertical.TScrollbar", card_bg, "#D1D1D6", "#AEAEB2"),
        ):
            style.configure(
                name,
                gripcount=0,
                background=thumb,
                darkcolor=trough,
                lightcolor=trough,
                troughcolor=trough,
                bordercolor=trough,
                arrowcolor="#8E8E93",
                arrowsize=self._px(7),
                width=self._px(9),
                relief="flat",
                borderwidth=0,
            )
            style.map(
                name,
                background=[("pressed", "#8E8E93"), ("active", active)],
                arrowcolor=[("disabled", trough)],
            )

    def _px(self, value: float) -> int:
        """逻辑像素 -> 按当前显示缩放倍率换算后的物理像素。"""
        return max(1, int(round(value * self.ui_scale)))

    def _init_window_geometry(self) -> None:
        left, top, work_w, work_h = _get_work_area(self.root)
        width, height, x, y, min_w, min_h = _compute_window_geometry(work_w, work_h, self.ui_scale)
        self.root.minsize(min_w, min_h)
        self.root.geometry(f"{width}x{height}+{left + x}+{top + y}")
        # 先按内容自然高度撑开初始窗口（不超过工作区），这样默认打开时整页可见；
        # 只有窗口小到装不下内容时，页面才需要滚动。
        self.root.update_idletasks()
        try:
            scrollbar_w = self.page.scrollbar.winfo_reqwidth()
        except tk.TclError:
            scrollbar_w = self._px(14)
        viewport_w = max(1, width - scrollbar_w)
        self._apply_responsive_layout(viewport_w)
        self.root.update_idletasks()
        self.page.refresh_now()
        self.root.update_idletasks()
        content_h = self.page.inner.winfo_reqheight()
        width, height, x, y, _, _ = _compute_window_geometry(
            work_w, work_h, self.ui_scale, content_height=content_h
        )
        self.root.geometry(f"{width}x{height}+{left + x}+{top + y}")

    # ---- 新界面：与 macOS SwiftUI 版对齐的卡片式布局 -------------------------
    def _make_section_header(self, parent: tk.Misc, title: str, icon_name: Optional[str]) -> tuple[tk.Frame, tk.Label]:
        theme = self.theme
        c = theme.c
        bg = c["page_bg"]
        row = tk.Frame(parent, bg=bg)
        if icon_name:
            glyph = theme.icon(icon_name)
            if glyph:
                tk.Label(row, text=glyph, font=theme.fonts["icon"], fg="#3A3A3C", bg=bg).pack(
                    side=tk.LEFT, padx=(0, self._px(5))
                )
        label = tk.Label(row, text=title, font=theme.fonts["section"], fg=c["text"], bg=bg)
        label.pack(side=tk.LEFT)
        return row, label

    def _make_card(self, parent: tk.Misc) -> Card:
        card = Card(parent, self.theme, bg=COLORS["page_bg"])
        card.pack(fill=tk.X, pady=(0, self._px(10)))
        return card

    def _build_ui(self) -> None:
        theme = self.theme
        px = self._px
        c = COLORS
        bg = c["page_bg"]
        card_bg = c["card_bg"]
        self.root.configure(background=bg)

        self.page = _ScrollablePage(
            self.root,
            background=bg,
            wheel_increment=px(18),
            on_resize=self._apply_responsive_layout,
        )
        self.page.pack(fill=tk.BOTH, expand=True)

        outer = tk.Frame(self.page.inner, bg=bg)
        outer.pack(fill=tk.BOTH, expand=True)
        self.outer = outer
        content = tk.Frame(outer, bg=bg)
        content.pack(fill=tk.BOTH, expand=True, padx=px(18), pady=px(12))
        self._content = content

        # ---- Header：标题 + 状态胶囊 + 副标题；右侧是 macOS 风格的大号开关 ----
        header = tk.Frame(content, bg=bg)
        header.pack(fill=tk.X, pady=(0, px(10)))
        header.columnconfigure(0, weight=1)
        self._header = header
        title_box = tk.Frame(header, bg=bg)
        self._title_box = title_box
        title_box.grid(row=0, column=0, sticky="nw")
        title_row = tk.Frame(title_box, bg=bg)
        self._title_row = title_row
        title_row.pack(anchor=tk.W)
        tk.Label(title_row, text="DevEco2API", font=theme.fonts["title"], fg=c["text"], bg=bg).pack(side=tk.LEFT)
        self.badge = StatusBadge(title_row, theme, bg=bg)
        self.badge.pack(side=tk.LEFT, padx=(px(10), 0))
        self._subtitle = tk.Label(
            title_box,
            text="Anthropic & OpenAI 本地网关 · 适配 ccswitch / Claude Code",
            font=theme.fonts["caption"],
            fg=c["secondary"],
            bg=bg,
            justify=tk.LEFT,
            anchor="w",
        )
        self._subtitle.pack(anchor=tk.W, pady=(px(4), 0))
        self.sw_power = Switch(header, theme, self.var_power, command=self._on_power_switch, bg=bg)
        self.sw_power.grid(row=0, column=1, sticky="e", padx=(px(10), 0))

        # ---- ccswitch 连接信息 ----
        conn_header, _ = self._make_section_header(content, "ccswitch 连接信息", "link")
        conn_header.pack(anchor=tk.W, padx=px(4), pady=(0, px(6)))
        conn_card = self._make_card(content)
        self._conn_card = conn_card
        conn = conn_card.body
        conn.columnconfigure(0, weight=1)

        mode_row = tk.Frame(conn, bg=card_bg)
        mode_row.pack(fill=tk.X, pady=(0, px(8)))
        mode_row.columnconfigure(0, weight=1)
        self._mode_row = mode_row
        self._mode_label = tk.Label(
            mode_row, text="兼容协议", font=theme.fonts["caption"], fg=c["secondary"], bg=card_bg,
        )
        self._mode_label.grid(row=0, column=0, sticky="w")
        self.seg_protocol = SegmentedControl(
            mode_row,
            theme,
            [
                ("anthropic", "Anthropic 兼容", "Anthropic 兼容"),
                ("openai", "OpenAI 兼容（带 /v1）", "OpenAI 兼容"),
            ],
            self.var_protocol_mode,
            command=self._on_protocol_mode_change,
            bg=card_bg,
        )
        self.seg_protocol.grid(row=0, column=1, sticky="e")

        self._url_label = tk.Label(
            conn,
            textvariable=self.var_url_label,
            font=theme.fonts["caption"],
            fg=c["secondary"],
            bg=card_bg,
            justify=tk.LEFT,
            anchor="w",
        )
        self._url_label.pack(fill=tk.X, pady=(0, px(4)))
        row_url = tk.Frame(conn, bg=card_bg)
        row_url.pack(fill=tk.X, pady=(0, px(8)))
        row_url.columnconfigure(0, weight=1)
        self.ed_url = LineEdit(row_url, theme, self.var_base_url, bg=card_bg, font_key="mono", readonly=True)
        self.ed_url.grid(row=0, column=0, sticky="ew", padx=(0, px(8)))
        self.btn_copy_url = UIButton(
            row_url, theme, "复制",
            lambda: self._copy(self.var_base_url.get(), self.btn_copy_url),
            icon="copy", min_width=62, bg=card_bg,
        )
        self.btn_copy_url.grid(row=0, column=1, sticky="e")

        self._key_label = tk.Label(
            conn,
            text="API Key（x-api-key / Bearer 通用）",
            font=theme.fonts["caption"],
            fg=c["secondary"],
            bg=card_bg,
            justify=tk.LEFT,
            anchor="w",
        )
        self._key_label.pack(fill=tk.X, pady=(0, px(4)))
        row_key = tk.Frame(conn, bg=card_bg)
        row_key.pack(fill=tk.X, pady=(0, px(8)))
        row_key.columnconfigure(0, weight=1)
        self.ed_api_key = LineEdit(row_key, theme, self.var_api_key, bg=card_bg, font_key="mono")
        self.ed_api_key.grid(row=0, column=0, sticky="ew", padx=(0, px(8)))
        self.btn_copy_key = UIButton(
            row_key, theme, "复制",
            lambda: self._copy(self.var_api_key.get(), self.btn_copy_key),
            icon="copy", min_width=62, bg=card_bg,
        )
        self.btn_copy_key.grid(row=0, column=1, sticky="e", padx=(0, px(6)))
        self.btn_random = UIButton(row_key, theme, "随机", self._regenerate_api_key, min_width=52, bg=card_bg)
        self.btn_random.grid(row=0, column=2, sticky="e")

        model_hdr = tk.Frame(conn, bg=card_bg)
        model_hdr.pack(fill=tk.X)
        model_hdr.columnconfigure(0, weight=1)
        self._model_label = tk.Label(
            model_hdr,
            text="默认模型（用于 claude-* 自动映射）",
            font=theme.fonts["caption"],
            fg=c["secondary"],
            bg=card_bg,
            justify=tk.LEFT,
            anchor="w",
        )
        self._model_label.grid(row=0, column=0, sticky="w")
        self.btn_refresh_models = UIButton(
            model_hdr, theme, "刷新上游模型", self.fetch_models_async, style="link", bg=card_bg, pad_x=4,
        )
        self.btn_refresh_models.grid(row=0, column=1, sticky="e", padx=(px(6), 0))
        row_model = tk.Frame(conn, bg=card_bg)
        row_model.pack(fill=tk.X, pady=(px(4), px(8)))
        row_model.columnconfigure(0, weight=1)
        self._model_row = row_model
        self.ed_model = LineEdit(row_model, theme, self.var_model, bg=card_bg, font_key="mono")
        self.ed_model.grid(row=0, column=0, sticky="ew", padx=(0, px(8)))
        self.btn_model_dropdown = UIButton(
            row_model, theme, "", self._show_models_menu, icon="chevron_down", min_width=26, bg=card_bg, pad_x=7,
        )
        self.btn_copy_model = UIButton(
            row_model, theme, "复制",
            lambda: self._copy(self.var_model.get(), self.btn_copy_model),
            icon="copy", min_width=62, bg=card_bg,
        )
        self.btn_copy_model.grid(row=0, column=2, sticky="e")
        self._model_dropdown_visible = False
        self._model_menu: Optional[tk.Menu] = None

        self._hint_label = tk.Label(
            conn,
            textvariable=self.var_protocol_hint,
            font=theme.fonts["caption2"],
            fg=c["secondary"],
            bg=card_bg,
            justify=tk.LEFT,
            anchor="w",
        )
        self._hint_label.pack(fill=tk.X, pady=(px(2), 0))

        # ---- 华为账号 ----
        acc_header, _ = self._make_section_header(content, "华为账号", "person")
        acc_header.pack(anchor=tk.W, padx=px(4), pady=(0, px(6)))
        acc_card = self._make_card(content)
        self._acc_card = acc_card
        acc = acc_card.body
        acc.columnconfigure(0, weight=1)
        self._acc_left = tk.Frame(acc, bg=card_bg)
        self._acc_left.columnconfigure(1, weight=1)
        self._acc_left.grid(row=0, column=0, sticky="ew")
        self.lbl_account_icon = tk.Label(
            self._acc_left,
            text=theme.icon("warning") or "⚠",
            font=theme.fonts["icon_button"],
            fg=c["orange"],
            bg=card_bg,
        )
        self.lbl_account_icon.grid(row=0, column=0, sticky="nw", padx=(0, px(6)), pady=(px(1), 0))
        self.lbl_account = tk.Label(
            self._acc_left,
            textvariable=self.var_account,
            font=theme.fonts["body_bold"],
            fg=c["orange"],
            bg=card_bg,
            justify=tk.LEFT,
            anchor="w",
        )
        self.lbl_account.grid(row=0, column=1, sticky="w")
        self._req_count_label = tk.Label(
            self._acc_left,
            textvariable=self.var_req_count,
            font=theme.fonts["caption2"],
            fg=c["secondary"],
            bg=card_bg,
            justify=tk.LEFT,
            anchor="w",
        )
        self._req_count_label.grid(row=1, column=1, sticky="w", pady=(px(2), 0))
        self.btn_login = UIButton(
            acc, theme, "登录华为账号", self.start_login_async,
            style="prominent", min_width=116, bg=card_bg,
        )
        self.btn_login.grid(row=0, column=1, sticky="e", padx=(px(10), 0))

        # ---- 代理设置 ----
        st_header, _ = self._make_section_header(content, "代理设置", "settings")
        st_header.pack(anchor=tk.W, padx=px(4), pady=(0, px(6)))
        st_card = self._make_card(content)
        self._st_card = st_card
        st = st_card.body
        st.columnconfigure(0, weight=1)
        row_port = tk.Frame(st, bg=card_bg)
        row_port.pack(fill=tk.X, pady=(0, px(4)))
        row_port.columnconfigure(0, weight=1)
        tk.Label(row_port, text="监听端口", font=theme.fonts["body"], fg=c["text"], bg=card_bg).grid(
            row=0, column=0, sticky="w"
        )
        self.ed_port = LineEdit(row_port, theme, self.var_port, bg=card_bg, font_key="mono", justify="right", width=52)
        self.ed_port.grid(row=0, column=1, sticky="e")

        self.cb_session_reuse = CheckBox(
            st, theme, "会话复用（防 5 次/分限流，推荐开启）", self.var_session_reuse, bg=card_bg,
        )
        self.cb_session_reuse.pack(anchor=tk.W, pady=px(4))
        self.cb_auto_map = CheckBox(
            st, theme, "自动映射 claude-* 模型名到默认模型", self.var_auto_map, bg=card_bg,
        )
        self.cb_auto_map.pack(anchor=tk.W, pady=px(4))
        self.cb_pass_through_images = CheckBox(
            st, theme, "图片模态透传（绕过白名单，直接发图给上游）", self.var_pass_through_images, bg=card_bg,
        )
        self.cb_pass_through_images.pack(anchor=tk.W, pady=px(4))
        self.cb_auto_start = CheckBox(
            st, theme, "打开软件时自动启动服务", self.var_auto_start, command=self._save_auto_start, bg=card_bg,
        )
        self.cb_auto_start.pack(anchor=tk.W, pady=px(4))
        self.cb_launch_at_login = CheckBox(
            st, theme, "开机自动启动（Windows 启动项）", self.var_launch_at_login,
            command=self._on_toggle_launch_at_login, bg=card_bg,
        )
        self.cb_launch_at_login.pack(anchor=tk.W, pady=px(4))
        self._checkboxes = (
            self.cb_session_reuse,
            self.cb_auto_map,
            self.cb_pass_through_images,
            self.cb_auto_start,
            self.cb_launch_at_login,
        )

        row_save = tk.Frame(st, bg=card_bg)
        row_save.pack(fill=tk.X, pady=(px(6), 0))
        self.btn_save = UIButton(row_save, theme, "保存并重启服务", self.save_and_restart, bg=card_bg, min_width=124)
        self.btn_save.pack(side=tk.RIGHT)

        # ---- 运行日志（可折叠的 DisclosureGroup：箭头 + 终端图标 + 标题）----
        log_header = tk.Frame(content, bg=bg, cursor="hand2")
        log_header.pack(anchor=tk.W, padx=px(4), pady=(0, px(6)))
        self._log_header = log_header
        self._log_chevron = tk.Label(
            log_header, text=theme.icon("chevron_down") or "▾", font=theme.fonts["icon"],
            fg=c["secondary"], bg=bg,
        )
        self._log_chevron.pack(side=tk.LEFT, padx=(0, px(5)))
        log_icon_glyph = theme.icon("terminal")
        self._log_icon = None
        if log_icon_glyph:
            self._log_icon = tk.Label(log_header, text=log_icon_glyph, font=theme.fonts["icon"], fg="#3A3A3C", bg=bg)
            self._log_icon.pack(side=tk.LEFT, padx=(0, px(5)))
        self._log_title = tk.Label(log_header, text="运行日志", font=theme.fonts["section"], fg=c["text"], bg=bg)
        self._log_title.pack(side=tk.LEFT)
        for widget in (log_header, self._log_chevron, self._log_title, self._log_icon):
            if widget is not None:
                widget.bind("<Button-1>", self._toggle_logs, add="+")

        self._log_expand = tk.Frame(content, bg=bg)
        self._log_expand.pack(fill=tk.X)
        self.log_view = LogView(self._log_expand, theme, bg=bg, height=136)
        self.log_view.pack(fill=tk.X)
        self.log_body = self.log_view.inner
        self.txt_log = self.log_view.text
        self._log_scrollbar = self.log_view.scrollbar
        row_clear = tk.Frame(self._log_expand, bg=bg)
        row_clear.pack(fill=tk.X, pady=(px(4), 0))
        self.btn_clear_log = UIButton(row_clear, theme, "清空日志", self.clear_log, style="link", bg=bg, pad_x=4)
        self.btn_clear_log.pack(side=tk.RIGHT)
        self._logs_expanded = True

        # 统一的鼠标滚轮分发：指针在日志区时先滚日志、到边界后继续滚整页；其余位置滚整页。
        self._bind_wheel_tree(self.page)
        self.root.bind_all("<MouseWheel>", self._on_mousewheel, add="+")
        self.root.bind_all("<Button-4>", self._on_x11_wheel, add="+")
        self.root.bind_all("<Button-5>", self._on_x11_wheel, add="+")

        self.var_account.trace_add("write", self._on_dynamic_text_changed)
        self.var_req_count.trace_add("write", self._on_dynamic_text_changed)

    # ---- 鼠标滚轮 ---------------------------------------------------------
    def _bind_wheel_tree(self, widget: tk.Misc) -> None:
        widget.bind("<MouseWheel>", self._on_mousewheel, add="+")
        widget.bind("<Button-4>", self._on_x11_wheel, add="+")
        widget.bind("<Button-5>", self._on_x11_wheel, add="+")
        for child in widget.winfo_children():
            self._bind_wheel_tree(child)

    def _is_descendant(self, widget: Optional[tk.Misc], ancestor: tk.Misc) -> bool:
        current = widget
        while current is not None:
            if current is ancestor:
                return True
            try:
                current = current.master
            except (AttributeError, tk.TclError):
                return False
        return False

    def _pointer_is_over_log(self) -> bool:
        try:
            widget = self.root.winfo_containing(self.root.winfo_pointerx(), self.root.winfo_pointery())
        except tk.TclError:
            return False
        return widget is not None and self._is_descendant(widget, self.log_body)

    def _scroll_page_lines(self, lines: int) -> None:
        if lines:
            self.page.canvas.yview_scroll(lines, "units")

    def _wheel_scroll(self, lines: int, *, over_log: Optional[bool] = None) -> None:
        """滚轮核心分发，`lines` 为正表示向下滚动。"""
        if not lines:
            return
        if over_log is None:
            over_log = self._pointer_is_over_log()
        if over_log:
            try:
                top, bottom = self.txt_log.yview()
            except tk.TclError:
                return
            if (lines < 0 and top > 0.001) or (lines > 0 and bottom < 0.999):
                self.txt_log.yview_scroll(lines, "units")
                return
            # 日志已到边界：把剩余滚动交给整页，避免鼠标停在日志上时页面“滚不动”。
        self._scroll_page_lines(lines)

    def _on_mousewheel(self, event: tk.Event) -> str:
        try:
            delta = int(event.delta)
        except (TypeError, ValueError, AttributeError):
            return "break"
        if delta == 0:
            return "break"
        if sys.platform == "darwin" and abs(delta) < 120:
            # macOS 的 delta 为小整数（按行计），不按 Windows 的 120 步进累计。
            self._wheel_scroll(-delta * WHEEL_LINES_PER_NOTCH)
            return "break"
        self._wheel_accum += delta
        notches = int(self._wheel_accum / 120)
        if notches == 0:
            return "break"
        self._wheel_accum -= notches * 120
        self._wheel_scroll(-notches * WHEEL_LINES_PER_NOTCH)
        return "break"

    def _on_x11_wheel(self, event: tk.Event) -> str:
        num = getattr(event, "num", 0)
        if num == 4:
            self._wheel_scroll(-WHEEL_LINES_PER_NOTCH)
        elif num == 5:
            self._wheel_scroll(WHEEL_LINES_PER_NOTCH)
        return "break"

    # ---- 响应式布局 -------------------------------------------------------
    def _on_dynamic_text_changed(self, *_args) -> None:
        if self._last_viewport_width > 0:
            self._apply_responsive_layout(self._last_viewport_width)
        self.page.schedule_refresh()

    def _toggle_logs(self, _event: Optional[tk.Event] = None) -> None:
        self._logs_expanded = not self._logs_expanded
        if self._logs_expanded:
            self._log_expand.pack(fill=tk.X, after=self._log_header)
            glyph = self.theme.icon("chevron_down") or "▾"
        else:
            self._log_expand.pack_forget()
            glyph = self.theme.icon("chevron_right") or "▸"
        self._log_chevron.configure(text=glyph)
        self.page.schedule_refresh()

    def _apply_responsive_layout(self, viewport_width: int) -> None:
        """根据滚动视口宽度调整换行 / 堆叠，确保所有控件始终落在视口内。"""
        viewport_width = int(viewport_width)
        if viewport_width <= 1:
            return
        self._last_viewport_width = viewport_width
        px = self._px
        content_w = max(px(100), viewport_width - px(36))
        # Card 左右各 12 逻辑像素内边距
        card_w = max(px(100), content_w - px(24))

        # Header：标题 + 开关同行；极窄窗口放不下时把开关移到标题下方并右对齐
        try:
            switch_w = self.sw_power.winfo_reqwidth()
        except tk.TclError:
            switch_w = px(50)
        title_w = self._title_row.winfo_reqwidth()
        header_stacked = content_w < title_w + switch_w + px(10) + px(2)
        if header_stacked != getattr(self, "_header_stacked", None):
            self._header_stacked = header_stacked
            self._title_box.grid_forget()
            self.sw_power.grid_forget()
            if header_stacked:
                self._title_box.grid(row=0, column=0, columnspan=2, sticky="w")
                self.sw_power.grid(row=1, column=0, columnspan=2, sticky="e", pady=(px(4), 0), padx=0)
            else:
                self._title_box.grid(row=0, column=0, columnspan=1, sticky="nw")
                self.sw_power.grid(row=0, column=1, sticky="e", padx=(px(10), 0), pady=0)
        if header_stacked:
            subtitle_w = content_w
        else:
            subtitle_w = max(px(110), content_w - switch_w - px(10))
        self._subtitle.configure(wraplength=subtitle_w)

        # 协议分段选择器：优先与“兼容协议”标签并排；并排放不下时先让控件改用短标签，
        # 仍放不下才把标签挪到分段控件上方。分段控件的可用宽度必须扣掉同一行的标签宽度。
        label_w = self._mode_label.winfo_reqwidth()
        gap = px(8)
        side_available = max(px(60), card_w - label_w - gap)
        if self.seg_protocol.normal_width() <= side_available:
            side_width = self.seg_protocol.normal_width()
        else:
            side_width = self.seg_protocol.compact_width()
        stacked = (label_w + gap + side_width) > card_w
        if stacked != getattr(self, "_mode_stacked", None):
            self._mode_stacked = stacked
            self._mode_label.grid_forget()
            self.seg_protocol.grid_forget()
            if stacked:
                self._mode_label.grid(row=0, column=0, sticky="w")
                self.seg_protocol.grid(row=1, column=0, sticky="w", pady=(px(6), 0))
            else:
                self._mode_label.grid(row=0, column=0, sticky="w")
                self.seg_protocol.grid(row=0, column=1, sticky="e")
        self.seg_protocol.set_available_width(card_w if stacked else side_available)

        for label in (self._url_label, self._key_label, self._hint_label):
            label.configure(wraplength=card_w)
        try:
            refresh_w = self.btn_refresh_models.winfo_reqwidth()
        except tk.TclError:
            refresh_w = px(96)
        self._model_label.configure(wraplength=max(px(70), card_w - refresh_w - px(8)))

        # 账号卡片：窄到放不下状态文字 + 按钮时，按钮换到下一行并拉满
        acc_stacked = card_w < px(260)
        if acc_stacked != getattr(self, "_acc_stacked", None):
            self._acc_stacked = acc_stacked
            self._acc_left.grid_forget()
            self.btn_login.grid_forget()
            if acc_stacked:
                self._acc_left.grid(row=0, column=0, sticky="ew")
                self.btn_login.grid(row=1, column=0, sticky="ew", pady=(px(8), 0), padx=0)
            else:
                self._acc_left.grid(row=0, column=0, sticky="ew")
                self.btn_login.grid(row=0, column=1, sticky="e", padx=(px(10), 0))
        if acc_stacked:
            wrap = max(px(60), card_w - px(28))
        else:
            try:
                login_w = self.btn_login.winfo_reqwidth()
            except tk.TclError:
                login_w = px(116)
            wrap = max(px(60), card_w - login_w - px(10) - px(28))
        self.lbl_account.configure(wraplength=wrap)
        self._req_count_label.configure(wraplength=wrap)

        for checkbox in self._checkboxes:
            checkbox.set_available_width(card_w)

        self.page.schedule_refresh()

    def _attach_log_handler(self) -> None:
        setup_logger("deveco2api", self.config.logging.get("level", "INFO"))
        handler = _TkLogHandler(lambda msg: self.root.after(0, self.append_log, msg))
        for name in ("deveco2api", "deveco2api.auth", "deveco2api.proxy", "deveco2api.anthropic"):
            lg = logging.getLogger(name)
            lg.setLevel(self.config.logging.get("level", "INFO"))
            lg.addHandler(handler)

    def _refresh_account_label(self) -> None:
        if self.config.deveco.auth.access_token:
            name = self.config.deveco.auth.user_name or ""
            self.var_account.set(f"已登录：{name}" if name else "已登录华为账号")
            self._set_account_style(self.theme.icon("check") or "✓", COLORS["green"])
            self.btn_login.set_text("重新登录")
        else:
            self.var_account.set("未登录华为账号")
            self._set_account_style(self.theme.icon("warning") or "!", COLORS["orange"])
            self.btn_login.set_text("登录华为账号")
        # 登录按钮在「登录华为账号 / 重新登录」之间切换时宽度会变，等几何请求刷新后
        # 重新计算账号文字的折行宽度，避免折行过窄或超出卡片。
        try:
            self.root.after_idle(self._relayout_after_account_change)
        except tk.TclError:
            pass

    def _relayout_after_account_change(self) -> None:
        if self._last_viewport_width > 0:
            self._apply_responsive_layout(self._last_viewport_width)
            self.page.schedule_refresh()

    def _set_account_style(self, icon: str, color: str) -> None:
        self.lbl_account_icon.configure(text=icon, fg=color)
        self.lbl_account.configure(fg=color)

    def _set_badge(self, text: str, fg: str, bg: str) -> None:
        self.var_status.set(text)
        self.badge.set(text, fg, bg)
        self.var_power.set(text in ("运行中", "启动中"))

    def _sync_power_switch(self) -> None:
        self.var_power.set(bool(self._is_running or self._is_starting))

    def _on_power_switch(self) -> None:
        """点击右上角开关：与 macOS 端 Toggle 一致，直接启停服务。"""
        self.toggle_server()

    def append_log(self, text: str) -> None:
        self.txt_log.configure(state=tk.NORMAL)
        self.txt_log.insert(tk.END, text.rstrip("\n") + "\n")
        self.txt_log.see(tk.END)
        self.txt_log.configure(state=tk.DISABLED)

    def clear_log(self) -> None:
        self.txt_log.configure(state=tk.NORMAL)
        self.txt_log.delete("1.0", tk.END)
        self.txt_log.configure(state=tk.DISABLED)

    def _copy(self, value: str, btn: UIButton) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(value)
        btn.set_text("已复制")

        def _restore() -> None:
            try:
                btn.set_text("复制")
            except tk.TclError:
                pass

        self.root.after(1500, _restore)

    def _regenerate_api_key(self) -> None:
        chars = string.ascii_letters + string.digits
        self.var_api_key.set("sk-deveco-" + "".join(random.choice(chars) for _ in range(24)))
        self.save_and_restart()

    def _on_toggle_launch_at_login(self) -> None:
        desired = bool(self.var_launch_at_login.get())
        ok, msg = _set_launch_at_login(desired)
        self.append_log(msg)
        if not ok:
            self.var_launch_at_login.set(_is_launch_at_login_enabled())
            messagebox.showwarning("开机自启", msg, parent=self.root)

    def _save_settings(self) -> bool:
        try:
            port = int(self.var_port.get().strip())
            if not (1 <= port <= 65535):
                raise ValueError("端口范围 1~65535")
        except ValueError as e:
            messagebox.showerror("配置错误", f"端口号无效: {e}", parent=self.root)
            return False

        self.config.server.port = port
        self.config.server.api_key = self.var_api_key.get().strip()
        self.config.deveco.model = self.var_model.get().strip() or "DeepSeek-V4.1-Flash-1017"
        self.config.deveco.session_reuse = bool(self.var_session_reuse.get())
        self.config.deveco.auto_map_claude_models = bool(self.var_auto_map.get())
        self.config.deveco.pass_through_images = bool(self.var_pass_through_images.get())
        save_config(self.config, self.config_path)
        self._save_ui_prefs()
        self.var_base_url.set(self._display_base_url())
        self.append_log(
            f"配置已保存 (model={self.config.deveco.model}, port={port}, session_reuse={self.config.deveco.session_reuse})"
        )
        return True

    def save_and_restart(self) -> None:
        if not self._save_settings():
            return
        if self._is_running or self._is_starting:
            self.stop_server()
            self.root.after(450, self.start_server)
        else:
            self.start_server()
        self._sync_power_switch()

    def toggle_server(self) -> None:
        if self._is_running or self._is_starting:
            self.stop_server()
        else:
            self.start_server()
        self._sync_power_switch()

    def start_server(self) -> None:
        if self._is_running or self._is_starting:
            return
        if not self._save_settings():
            return

        self._is_starting = True
        self._set_badge("启动中", COLORS["orange"], COLORS["orange_bg"])
        self.append_log(f"正在启动 DevEco2API ({self._base_url()}) ...")

        cfg = self.config
        cfg_path = str(self.config_path)
        app = create_app(cfg, cfg_path)
        uv_cfg = uvicorn.Config(
            app,
            host=cfg.server.host,
            port=cfg.server.port,
            log_level="warning",
            log_config=None,
            access_log=False,
            loop="asyncio",
        )
        server = uvicorn.Server(uv_cfg)
        self._uvicorn_server = server

        def _runner():
            try:
                server.run()
            except Exception as e:
                self.root.after(0, self.append_log, f"服务异常退出: {e}")
            finally:
                self.root.after(0, self._on_server_stopped)

        t = threading.Thread(target=_runner, daemon=True)
        self._server_thread = t
        t.start()
        self.root.after(500, self._check_started)

    def _check_started(self) -> None:
        if self._uvicorn_server is None:
            return
        if self._uvicorn_server.started:
            self._is_starting = False
            self._is_running = True
            self._set_badge("运行中", COLORS["green"], COLORS["green_bg"])
            self.append_log(f"服务已就绪: {self._base_url()} (OpenAI & Anthropic)")
            return
        if self._server_thread and self._server_thread.is_alive():
            self.root.after(300, self._check_started)

    def stop_server(self) -> None:
        if self._uvicorn_server is not None:
            self.append_log("正在停止服务...")
            self._uvicorn_server.should_exit = True
        self._is_running = False
        self._is_starting = False
        self._set_badge("已停止", COLORS["secondary"], COLORS["gray_bg"])

    def _on_server_stopped(self) -> None:
        self._uvicorn_server = None
        self._is_running = False
        self._is_starting = False
        self._set_badge("已停止", COLORS["secondary"], COLORS["gray_bg"])
        self.append_log("服务已停止")

    def start_login_async(self) -> None:
        if self._is_logging_in:
            return
        self._is_logging_in = True
        self.btn_login.set_enabled(False)
        self.btn_login.set_text("登录中...")
        self.append_log("正在启动华为账号 OAuth 登录，请在浏览器中完成授权...")

        def _worker():
            try:
                result = login_interactive(self.config)
                save_login_result(self.config, result, str(self.config_path))
                self.root.after(0, self._on_login_done, True, "")
            except Exception as e:
                self.root.after(0, self._on_login_done, False, str(e))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_login_done(self, ok: bool, err: str) -> None:
        self._is_logging_in = False
        self.btn_login.set_enabled(True)
        self._refresh_account_label()
        if ok:
            self.append_log("华为账号登录成功！")
        else:
            self.append_log(f"华为账号登录未完成: {err}")
            messagebox.showwarning("登录未完成", err, parent=self.root)

    def fetch_models_async(self) -> None:
        if not self._is_running:
            self.append_log("请先开启服务后再拉取模型列表")
            return
        url = f"{self._base_url()}/v1/models"
        api_key = self.var_api_key.get().strip()

        def _worker():
            req = urllib.request.Request(
                url,
                headers={"Authorization": f"Bearer {api_key}", "x-api-key": api_key},
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    data = json.loads(r.read().decode("utf-8"))
                ids = [m["id"] for m in data.get("data", []) if m.get("id")]
                self.root.after(0, self._on_models_loaded, ids, "")
            except Exception as e:
                self.root.after(0, self._on_models_loaded, [], str(e))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_models_loaded(self, ids: list[str], err: str) -> None:
        if err:
            self.append_log(f"拉取模型列表失败: {err}")
            return
        self._available_models = ids
        self._rebuild_model_menu()
        self.append_log(f"已获取 {len(ids)} 个可用模型: {', '.join(ids)}")

    def _rebuild_model_menu(self) -> None:
        """刷新模型下拉菜单；有模型时才显示输入框右侧的下拉箭头按钮（同 macOS 版）。"""
        old = self._model_menu
        if old is not None:
            try:
                old.destroy()
            except tk.TclError:
                pass
        self._model_menu = None
        if not self._available_models:
            return
        menu = tk.Menu(
            self.root,
            tearoff=0,
            font=self.theme.fonts["body"],
            bg=COLORS["card_bg"],
            fg=COLORS["text"],
            activebackground=COLORS["accent"],
            activeforeground="#FFFFFF",
            bd=0,
            activeborderwidth=0,
        )
        for model_id in self._available_models:
            menu.add_command(label=model_id, command=lambda m=model_id: self.var_model.set(m))
        self._model_menu = menu
        if not self._model_dropdown_visible:
            self._model_dropdown_visible = True
            self.btn_model_dropdown.grid(row=0, column=1, sticky="e", padx=(0, self._px(8)))

    def _show_models_menu(self) -> None:
        if not self._available_models or self._model_menu is None:
            return
        try:
            x = self.btn_model_dropdown.winfo_rootx()
            y = self.btn_model_dropdown.winfo_rooty() + self.btn_model_dropdown.winfo_height()
            self._model_menu.tk_popup(x, y)
        except tk.TclError:
            pass
        finally:
            try:
                self._model_menu.grab_release()
            except tk.TclError:
                pass

    def _poll_status(self) -> None:
        if self._is_running:
            url = f"{self._base_url()}/api/status"

            def _worker():
                try:
                    with urllib.request.urlopen(url, timeout=1.5) as r:
                        st = json.loads(r.read().decode("utf-8"))
                    self.root.after(0, self._apply_status, st)
                except Exception:
                    pass

            threading.Thread(target=_worker, daemon=True).start()
        self.root.after(3000, self._poll_status)

    def _apply_status(self, st: dict) -> None:
        cnt = st.get("request_count", 0)
        self.var_req_count.set(f"本次运行已转发 {cnt} 次请求" if cnt > 0 else "")
        if st.get("logged_in") and not self.config.deveco.auth.access_token:
            self.config = load_config(self.config_path)
            self._refresh_account_label()

    def _on_close(self) -> None:
        if self._uvicorn_server is not None:
            self._uvicorn_server.should_exit = True
        self.root.destroy()


def main() -> int:
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    root = tk.Tk()
    DevEco2APIWindow(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
