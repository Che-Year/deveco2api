#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DevEco2API Windows 桌面端（基于标准库 Tkinter，支持 PyInstaller 单文件打包）。

功能对齐 macOS SwiftUI 版：
- 内置服务总开关与状态指示（运行中 / 启动中 / 已停止）
- ccswitch 连接信息区：一键复制 Base URL、API Key（可随机生成）、默认模型（支持从 /v1/models 刷新下拉）
- 华为账号登录状态与「登录华为账号」按钮（后台线程执行 OAuth 回调）
- 代理设置：端口、会话复用（防 5 次/分限流）、自动映射 claude-* 模型名、启动自动开启、开机自动启动（写入 HKCU Run 注册表）
- 实时运行日志面板
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import string
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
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
_WRAP_TOKEN_RE = re.compile(r"[A-Za-z0-9_.*+/%-]+|\s+|.")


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


def _wrap_text_to_width(text: str, font: tkfont.Font, max_width: int) -> str:
    """把文本按像素宽度折行；英文单词/版本号尽量不拆开，超长 token 才按字符拆。"""
    if max_width <= 1 or not text:
        return text
    reflowed: list[str] = []
    for paragraph in text.split("\n"):
        tokens = _WRAP_TOKEN_RE.findall(paragraph)
        line = ""
        for token in tokens:
            if font.measure(line + token) <= max_width:
                line += token
                continue
            if line.strip():
                reflowed.append(line.rstrip())
                line = ""
            token = token.lstrip() if token.isspace() else token
            if not token:
                continue
            while font.measure(token) > max_width and len(token) > 1:
                cut = len(token) - 1
                while cut > 1 and font.measure(token[:cut]) > max_width:
                    cut -= 1
                reflowed.append(token[:cut])
                token = token[cut:]
            line = token
        reflowed.append(line.rstrip())
    return "\n".join(reflowed)


class _ScrollablePage(ttk.Frame):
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

        self.inner = ttk.Frame(self.canvas)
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
        self._header_compact: Optional[bool] = None
        self._cards_compact: Optional[bool] = None
        self._wheel_accum = 0
        self._last_viewport_width = 0
        self._wrap_font = tkfont.nametofont("TkDefaultFont")
        self._checkbutton_specs: list[tuple[ttk.Checkbutton, str]] = []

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
        style = ttk.Style()
        if sys.platform == "win32":
            try:
                style.theme_use("vista")
            except Exception:
                pass
        style.configure("Title.TLabel", font=("Microsoft YaHei UI" if sys.platform == "win32" else "PingFang SC", 16, "bold"))
        style.configure("Sub.TLabel", foreground="#666666")
        style.configure("Section.TLabelframe.Label", font=("Microsoft YaHei UI" if sys.platform == "win32" else "PingFang SC", 10, "bold"))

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
        viewport_w = max(1, width - self.page.scrollbar.winfo_reqwidth())
        self._apply_responsive_layout(viewport_w)
        self.root.update_idletasks()
        content_h = self.page.inner.winfo_reqheight()
        width, height, x, y, _, _ = _compute_window_geometry(
            work_w, work_h, self.ui_scale, content_height=content_h
        )
        self.root.geometry(f"{width}x{height}+{left + x}+{top + y}")

    def _add_checkbutton(self, parent: tk.Misc, text: str, variable: tk.Variable, command=None) -> ttk.Checkbutton:
        kwargs = {"text": text, "variable": variable}
        if command is not None:
            kwargs["command"] = command
        cb = ttk.Checkbutton(parent, **kwargs)
        cb.pack(anchor=tk.W, pady=self._px(2))
        # ttk.Checkbutton 没有 wraplength 选项，窄窗口下由 _apply_responsive_layout 重新折行。
        self._checkbutton_specs.append((cb, text))
        return cb

    def _build_ui(self) -> None:
        bg = self.root.cget("background")
        self.page = _ScrollablePage(
            self.root,
            background=bg,
            wheel_increment=self._px(18),
            on_resize=self._apply_responsive_layout,
        )
        self.page.pack(fill=tk.BOTH, expand=True)

        outer = ttk.Frame(self.page.inner, padding=self._px(16))
        outer.pack(fill=tk.BOTH, expand=True)
        self.outer = outer

        # Header + power toggle
        header = ttk.Frame(outer)
        header.pack(fill=tk.X, pady=(0, self._px(12)))
        header.columnconfigure(0, weight=1)
        self._header = header

        self._title_box = ttk.Frame(header)
        top_line = ttk.Frame(self._title_box)
        top_line.pack(anchor=tk.W)
        ttk.Label(top_line, text="DevEco2API", style="Title.TLabel").pack(side=tk.LEFT)
        self.lbl_badge = tk.Label(
            top_line,
            textvariable=self.var_status,
            font=("Microsoft YaHei UI" if sys.platform == "win32" else "PingFang SC", 9, "bold"),
            fg="#666666",
            bg="#e5e7eb",
            padx=self._px(8),
            pady=self._px(2),
        )
        self.lbl_badge.pack(side=tk.LEFT, padx=(self._px(10), 0))

        self._subtitle = ttk.Label(
            self._title_box,
            text="Anthropic & OpenAI 本地网关 · 适配 ccswitch / Claude Code",
            style="Sub.TLabel",
            justify=tk.LEFT,
        )
        self._subtitle.pack(anchor=tk.W, pady=(self._px(3), 0))

        self.btn_power = ttk.Button(header, text="开启服务", width=12, command=self.toggle_server)
        # 初始按宽布局摆放，_apply_responsive_layout 负责窄窗口下切换为上下排布。
        self._title_box.grid(row=0, column=0, sticky="ew")
        self.btn_power.grid(row=0, column=1, sticky="e", padx=(self._px(8), 0))

        # ccswitch Connection Card
        conn = ttk.Labelframe(outer, text="ccswitch 连接信息", style="Section.TLabelframe", padding=self._px(12))
        conn.pack(fill=tk.X, pady=(0, self._px(10)))
        self._conn = conn

        mode_row = ttk.Frame(conn)
        mode_row.pack(fill=tk.X, pady=(0, self._px(8)))
        self._mode_row = mode_row
        mode_row.columnconfigure(1, weight=1)
        self._mode_label = ttk.Label(mode_row, text="兼容协议", style="Sub.TLabel")
        self._radio_anthropic = ttk.Radiobutton(
            mode_row,
            text="Anthropic 兼容",
            value="anthropic",
            variable=self.var_protocol_mode,
            command=self._on_protocol_mode_change,
        )
        self._radio_openai = ttk.Radiobutton(
            mode_row,
            text="OpenAI 兼容（带 /v1）",
            value="openai",
            variable=self.var_protocol_mode,
            command=self._on_protocol_mode_change,
        )
        self._mode_label.grid(row=0, column=0, sticky="w")
        self._radio_anthropic.grid(row=0, column=2, sticky="e")
        self._radio_openai.grid(row=0, column=3, sticky="e", padx=(self._px(10), 0))

        self._url_label = ttk.Label(conn, textvariable=self.var_url_label, style="Sub.TLabel", justify=tk.LEFT)
        self._url_label.pack(anchor=tk.W)
        row_url = ttk.Frame(conn)
        row_url.pack(fill=tk.X, pady=(self._px(3), self._px(8)))
        row_url.columnconfigure(0, weight=1)
        ent_url = ttk.Entry(row_url, textvariable=self.var_base_url, state="readonly", font=("Consolas", 10), width=1)
        ent_url.grid(row=0, column=0, sticky="ew", padx=(0, self._px(6)))
        self.btn_copy_url = ttk.Button(
            row_url, text="复制", width=8, command=lambda: self._copy(self.var_base_url.get(), self.btn_copy_url)
        )
        self.btn_copy_url.grid(row=0, column=1, sticky="e")

        self._key_label = ttk.Label(
            conn, text="API Key（x-api-key / Bearer 通用）", style="Sub.TLabel", justify=tk.LEFT
        )
        self._key_label.pack(anchor=tk.W)
        row_key = ttk.Frame(conn)
        row_key.pack(fill=tk.X, pady=(self._px(3), self._px(8)))
        row_key.columnconfigure(0, weight=1)
        ttk.Entry(row_key, textvariable=self.var_api_key, font=("Consolas", 10), width=1).grid(
            row=0, column=0, sticky="ew", padx=(0, self._px(6))
        )
        self.btn_copy_key = ttk.Button(
            row_key, text="复制", width=8, command=lambda: self._copy(self.var_api_key.get(), self.btn_copy_key)
        )
        self.btn_copy_key.grid(row=0, column=2, sticky="e")
        ttk.Button(row_key, text="随机", width=6, command=self._regenerate_api_key).grid(
            row=0, column=1, sticky="e", padx=(0, self._px(4))
        )

        model_hdr = ttk.Frame(conn)
        model_hdr.pack(fill=tk.X)
        model_hdr.columnconfigure(0, weight=1)
        self._model_hdr = model_hdr
        self._model_label = ttk.Label(
            model_hdr, text="默认模型（用于 claude-* 自动映射）", style="Sub.TLabel", justify=tk.LEFT
        )
        self._model_label.grid(row=0, column=0, sticky="w")
        self._model_refresh_btn = ttk.Button(model_hdr, text="刷新上游模型", command=self.fetch_models_async)
        self._model_refresh_btn.grid(row=0, column=1, sticky="e", padx=(self._px(8), 0))

        row_model = ttk.Frame(conn)
        row_model.pack(fill=tk.X, pady=(self._px(3), self._px(6)))
        row_model.columnconfigure(0, weight=1)
        self.cmb_model = ttk.Combobox(
            row_model,
            textvariable=self.var_model,
            values=self._available_models,
            font=("Consolas", 10),
            width=1,
        )
        self.cmb_model.grid(row=0, column=0, sticky="ew", padx=(0, self._px(6)))
        self.btn_copy_model = ttk.Button(
            row_model, text="复制", width=8, command=lambda: self._copy(self.var_model.get(), self.btn_copy_model)
        )
        self.btn_copy_model.grid(row=0, column=1, sticky="e")

        self._hint_label = ttk.Label(
            conn,
            textvariable=self.var_protocol_hint,
            style="Sub.TLabel",
            justify=tk.LEFT,
        )
        self._hint_label.pack(anchor=tk.W, pady=(self._px(2), 0))

        # Huawei Account Card
        acc = ttk.Labelframe(outer, text="华为账号", style="Section.TLabelframe", padding=self._px(12))
        acc.pack(fill=tk.X, pady=(0, self._px(10)))
        acc.columnconfigure(0, weight=1)
        self._acc = acc

        self._acc_left = ttk.Frame(acc)
        self._acc_left.columnconfigure(0, weight=1)
        self.lbl_account = ttk.Label(self._acc_left, textvariable=self.var_account, justify=tk.LEFT)
        self.lbl_account.grid(row=0, column=0, sticky="w")
        self._req_count_label = ttk.Label(
            self._acc_left, textvariable=self.var_req_count, style="Sub.TLabel", justify=tk.LEFT
        )
        self._req_count_label.grid(row=1, column=0, sticky="w")
        self._acc_left.grid(row=0, column=0, sticky="ew")
        self.btn_login = ttk.Button(acc, text="登录华为账号", width=14, command=self.start_login_async)
        self.btn_login.grid(row=0, column=1, sticky="e", padx=(self._px(8), 0))

        # Settings Card
        st = ttk.Labelframe(outer, text="代理设置", style="Section.TLabelframe", padding=self._px(12))
        st.pack(fill=tk.X, pady=(0, self._px(10)))
        self._st = st

        row_port = ttk.Frame(st)
        row_port.pack(fill=tk.X, pady=(0, self._px(6)))
        row_port.columnconfigure(0, weight=1)
        ttk.Label(row_port, text="监听端口").grid(row=0, column=0, sticky="w")
        ttk.Entry(row_port, textvariable=self.var_port, width=10, font=("Consolas", 10)).grid(
            row=0, column=1, sticky="e"
        )

        self._add_checkbutton(st, "会话复用（防 5 次/分限流，推荐开启）", self.var_session_reuse)
        self._add_checkbutton(st, "自动映射 claude-* 模型名到默认模型", self.var_auto_map)
        self._add_checkbutton(st, "图片模态透传（绕过白名单，直接发图给上游）", self.var_pass_through_images)
        self._add_checkbutton(st, "打开软件时自动启动服务", self.var_auto_start, command=self._save_auto_start)
        self._add_checkbutton(
            st,
            "开机自动启动（Windows 启动项）",
            self.var_launch_at_login,
            command=self._on_toggle_launch_at_login,
        )

        row_save = ttk.Frame(st)
        row_save.pack(fill=tk.X, pady=(self._px(8), 0))
        ttk.Button(row_save, text="保存并重启服务", command=self.save_and_restart).pack(side=tk.RIGHT)

        # Log Pane
        log_frame = ttk.Labelframe(outer, text="运行日志", style="Section.TLabelframe", padding=self._px(8))
        log_frame.pack(fill=tk.BOTH, expand=True)
        self._log_frame = log_frame

        self.log_body = ttk.Frame(log_frame)
        self.log_body.pack(fill=tk.BOTH, expand=True)
        self.log_body.columnconfigure(0, weight=1)
        self.log_body.rowconfigure(0, weight=1)
        self.txt_log = tk.Text(
            self.log_body,
            height=8,
            width=1,
            font=("Consolas", 9),
            state=tk.DISABLED,
            wrap=tk.WORD,
            undo=False,
        )
        self.txt_log.grid(row=0, column=0, sticky="nsew")
        self.log_scroll = ttk.Scrollbar(self.log_body, orient=tk.VERTICAL, command=self.txt_log.yview)
        self.log_scroll.grid(row=0, column=1, sticky="ns")
        self.txt_log.configure(yscrollcommand=self.log_scroll.set)

        ttk.Button(log_frame, text="清空日志", command=self.clear_log).pack(anchor=tk.E, pady=(self._px(4), 0))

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

    def _reflow_mode_row(self, compact: bool) -> None:
        for widget in (self._mode_label, self._radio_anthropic, self._radio_openai):
            widget.grid_forget()
        if compact:
            self._mode_row.columnconfigure(1, weight=0)
            self._mode_label.grid(row=0, column=0, sticky="w", pady=(0, self._px(4)))
            self._radio_anthropic.grid(row=1, column=0, sticky="w")
            self._radio_openai.grid(row=2, column=0, sticky="w")
        else:
            self._mode_row.columnconfigure(1, weight=1)
            self._mode_label.grid(row=0, column=0, sticky="w")
            self._radio_anthropic.grid(row=0, column=2, sticky="e")
            self._radio_openai.grid(row=0, column=3, sticky="e", padx=(self._px(10), 0))

    def _reflow_model_header(self, compact: bool) -> None:
        self._model_label.grid_forget()
        self._model_refresh_btn.grid_forget()
        if compact:
            self._model_label.grid(row=0, column=0, sticky="w")
            self._model_refresh_btn.grid(row=1, column=0, sticky="e", pady=(self._px(6), 0))
        else:
            self._model_label.grid(row=0, column=0, sticky="w")
            self._model_refresh_btn.grid(row=0, column=1, sticky="e", padx=(self._px(8), 0))

    def _reflow_account(self, compact: bool) -> None:
        self._acc_left.grid_forget()
        self.btn_login.grid_forget()
        if compact:
            self._acc_left.grid(row=0, column=0, sticky="ew")
            self.btn_login.grid(row=1, column=0, sticky="ew", pady=(self._px(8), 0))
        else:
            self._acc_left.grid(row=0, column=0, sticky="ew")
            self.btn_login.grid(row=0, column=1, sticky="e", padx=(self._px(8), 0))

    def _apply_responsive_layout(self, viewport_width: int) -> None:
        """根据滚动视口宽度调整换行/堆叠，确保所有控件始终落在视口内。"""
        viewport_width = int(viewport_width)
        if viewport_width <= 1:
            return
        self._last_viewport_width = viewport_width
        content_w = max(self._px(100), viewport_width - self._px(32))
        card_w = max(self._px(80), content_w - self._px(28))

        header_compact = viewport_width < self._px(430)
        if header_compact != self._header_compact:
            self._header_compact = header_compact
            if header_compact:
                self._title_box.grid_configure(row=0, column=0, sticky="ew")
                self.btn_power.grid_configure(
                    row=1, column=0, sticky="ew", pady=(self._px(8), 0), padx=0
                )
            else:
                self._title_box.grid_configure(row=0, column=0, sticky="ew")
                self.btn_power.grid_configure(
                    row=0, column=1, sticky="e", pady=0, padx=(self._px(8), 0)
                )
        if header_compact:
            subtitle_w = content_w
        else:
            try:
                button_w = self.btn_power.winfo_reqwidth()
            except tk.TclError:
                button_w = self._px(96)
            subtitle_w = max(self._px(120), content_w - button_w - self._px(8))
        self._subtitle.configure(wraplength=subtitle_w)

        cards_compact = viewport_width < self._px(520)
        if cards_compact != self._cards_compact:
            self._cards_compact = cards_compact
            self._reflow_mode_row(cards_compact)
            self._reflow_model_header(cards_compact)
            self._reflow_account(cards_compact)

        for label in (self._hint_label, self._url_label, self._key_label):
            label.configure(wraplength=card_w)
        if cards_compact:
            self.lbl_account.configure(wraplength=card_w)
            self._req_count_label.configure(wraplength=card_w)
            self._model_label.configure(wraplength=card_w)
        else:
            try:
                login_w = self.btn_login.winfo_reqwidth()
                refresh_w = self._model_refresh_btn.winfo_reqwidth()
            except tk.TclError:
                login_w = refresh_w = self._px(96)
            account_w = max(self._px(120), card_w - login_w - self._px(8))
            self.lbl_account.configure(wraplength=account_w)
            self._req_count_label.configure(wraplength=account_w)
            self._model_label.configure(wraplength=max(self._px(120), card_w - refresh_w - self._px(8)))

        check_w = max(self._px(80), card_w - self._px(26))
        for cb, original_text in self._checkbutton_specs:
            wrapped = _wrap_text_to_width(original_text, self._wrap_font, check_w)
            if str(cb.cget("text")) != wrapped:
                cb.configure(text=wrapped)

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
            self.lbl_account.configure(foreground="#15803d")
            self.btn_login.configure(text="重新登录")
        else:
            self.var_account.set("未登录华为账号")
            self.lbl_account.configure(foreground="#c2410c")
            self.btn_login.configure(text="登录华为账号")

    def _set_badge(self, text: str, fg: str, bg: str) -> None:
        self.var_status.set(text)
        self.lbl_badge.configure(fg=fg, bg=bg)

    def append_log(self, text: str) -> None:
        self.txt_log.configure(state=tk.NORMAL)
        self.txt_log.insert(tk.END, text.rstrip("\n") + "\n")
        self.txt_log.see(tk.END)
        self.txt_log.configure(state=tk.DISABLED)

    def clear_log(self) -> None:
        self.txt_log.configure(state=tk.NORMAL)
        self.txt_log.delete("1.0", tk.END)
        self.txt_log.configure(state=tk.DISABLED)

    def _copy(self, value: str, btn: ttk.Button) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(value)
        old = btn.cget("text")
        btn.configure(text="已复制")
        self.root.after(1500, lambda: btn.configure(text=old))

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

    def toggle_server(self) -> None:
        if self._is_running or self._is_starting:
            self.stop_server()
        else:
            self.start_server()

    def start_server(self) -> None:
        if self._is_running or self._is_starting:
            return
        if not self._save_settings():
            return

        self._is_starting = True
        self._set_badge("启动中", "#b45309", "#fef3c7")
        self.btn_power.configure(text="停止服务")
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
            self._set_badge("运行中", "#15803d", "#dcfce7")
            self.btn_power.configure(text="停止服务")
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
        self._set_badge("已停止", "#666666", "#e5e7eb")
        self.btn_power.configure(text="开启服务")

    def _on_server_stopped(self) -> None:
        self._uvicorn_server = None
        self._is_running = False
        self._is_starting = False
        self._set_badge("已停止", "#666666", "#e5e7eb")
        self.btn_power.configure(text="开启服务")
        self.append_log("服务已停止")

    def start_login_async(self) -> None:
        if self._is_logging_in:
            return
        self._is_logging_in = True
        self.btn_login.configure(state=tk.DISABLED, text="登录中...")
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
        self.btn_login.configure(state=tk.NORMAL)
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
        self.cmb_model.configure(values=ids)
        self.append_log(f"已获取 {len(ids)} 个可用模型: {', '.join(ids)}")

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
