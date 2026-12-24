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
import string
import sys
import threading
import tkinter as tk
import urllib.error
import urllib.request
from pathlib import Path
from tkinter import messagebox, scrolledtext, ttk
from typing import Optional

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
        self.root.geometry("560x680")
        self.root.minsize(520, 620)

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

    def _build_ui(self) -> None:
        outer = ttk.Frame(self.root, padding=16)
        outer.pack(fill=tk.BOTH, expand=True)

        # Header + power toggle
        header = ttk.Frame(outer)
        header.pack(fill=tk.X, pady=(0, 12))

        title_box = ttk.Frame(header)
        title_box.pack(side=tk.LEFT, fill=tk.X, expand=True)

        top_line = ttk.Frame(title_box)
        top_line.pack(anchor=tk.W)
        ttk.Label(top_line, text="DevEco2API", style="Title.TLabel").pack(side=tk.LEFT)
        self.lbl_badge = tk.Label(
            top_line,
            textvariable=self.var_status,
            font=("Microsoft YaHei UI" if sys.platform == "win32" else "PingFang SC", 9, "bold"),
            fg="#666666",
            bg="#e5e7eb",
            padx=8,
            pady=2,
        )
        self.lbl_badge.pack(side=tk.LEFT, padx=(10, 0))

        ttk.Label(
            title_box,
            text="Anthropic & OpenAI 本地网关 · 适配 ccswitch / Claude Code",
            style="Sub.TLabel",
        ).pack(anchor=tk.W, pady=(3, 0))

        self.btn_power = ttk.Button(header, text="开启服务", width=12, command=self.toggle_server)
        self.btn_power.pack(side=tk.RIGHT, padx=(8, 0))

        # ccswitch Connection Card
        conn = ttk.Labelframe(outer, text="ccswitch 连接信息", style="Section.TLabelframe", padding=12)
        conn.pack(fill=tk.X, pady=(0, 10))

        mode_row = ttk.Frame(conn)
        mode_row.pack(fill=tk.X, pady=(0, 8))
        ttk.Label(mode_row, text="兼容协议", style="Sub.TLabel").pack(side=tk.LEFT)
        ttk.Radiobutton(
            mode_row,
            text="OpenAI 兼容（带 /v1）",
            value="openai",
            variable=self.var_protocol_mode,
            command=self._on_protocol_mode_change,
        ).pack(side=tk.RIGHT, padx=(10, 0))
        ttk.Radiobutton(
            mode_row,
            text="Anthropic 兼容",
            value="anthropic",
            variable=self.var_protocol_mode,
            command=self._on_protocol_mode_change,
        ).pack(side=tk.RIGHT)

        ttk.Label(conn, textvariable=self.var_url_label, style="Sub.TLabel").pack(anchor=tk.W)
        row_url = ttk.Frame(conn)
        row_url.pack(fill=tk.X, pady=(3, 8))
        ent_url = ttk.Entry(row_url, textvariable=self.var_base_url, state="readonly", font=("Consolas", 10))
        ent_url.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.btn_copy_url = ttk.Button(row_url, text="复制", width=8, command=lambda: self._copy(self.var_base_url.get(), self.btn_copy_url))
        self.btn_copy_url.pack(side=tk.RIGHT)

        ttk.Label(conn, text="API Key（x-api-key / Bearer 通用）", style="Sub.TLabel").pack(anchor=tk.W)
        row_key = ttk.Frame(conn)
        row_key.pack(fill=tk.X, pady=(3, 8))
        ttk.Entry(row_key, textvariable=self.var_api_key, font=("Consolas", 10)).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.btn_copy_key = ttk.Button(row_key, text="复制", width=8, command=lambda: self._copy(self.var_api_key.get(), self.btn_copy_key))
        self.btn_copy_key.pack(side=tk.RIGHT)
        ttk.Button(row_key, text="随机", width=6, command=self._regenerate_api_key).pack(side=tk.RIGHT, padx=(0, 4))

        model_hdr = ttk.Frame(conn)
        model_hdr.pack(fill=tk.X)
        ttk.Label(model_hdr, text="默认模型（用于 claude-* 自动映射）", style="Sub.TLabel").pack(side=tk.LEFT)
        ttk.Button(model_hdr, text="刷新上游模型", command=self.fetch_models_async).pack(side=tk.RIGHT)

        row_model = ttk.Frame(conn)
        row_model.pack(fill=tk.X, pady=(3, 6))
        self.cmb_model = ttk.Combobox(row_model, textvariable=self.var_model, values=self._available_models, font=("Consolas", 10))
        self.cmb_model.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.btn_copy_model = ttk.Button(row_model, text="复制", width=8, command=lambda: self._copy(self.var_model.get(), self.btn_copy_model))
        self.btn_copy_model.pack(side=tk.RIGHT)

        ttk.Label(
            conn,
            textvariable=self.var_protocol_hint,
            style="Sub.TLabel",
            wraplength=490,
        ).pack(anchor=tk.W, pady=(2, 0))

        # Huawei Account Card
        acc = ttk.Labelframe(outer, text="华为账号", style="Section.TLabelframe", padding=12)
        acc.pack(fill=tk.X, pady=(0, 10))

        acc_left = ttk.Frame(acc)
        acc_left.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.lbl_account = ttk.Label(acc_left, textvariable=self.var_account)
        self.lbl_account.pack(anchor=tk.W)
        ttk.Label(acc_left, textvariable=self.var_req_count, style="Sub.TLabel").pack(anchor=tk.W)

        self.btn_login = ttk.Button(acc, text="登录华为账号", width=14, command=self.start_login_async)
        self.btn_login.pack(side=tk.RIGHT)

        # Settings Card
        st = ttk.Labelframe(outer, text="代理设置", style="Section.TLabelframe", padding=12)
        st.pack(fill=tk.X, pady=(0, 10))

        row_port = ttk.Frame(st)
        row_port.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(row_port, text="监听端口").pack(side=tk.LEFT)
        ttk.Entry(row_port, textvariable=self.var_port, width=10, font=("Consolas", 10)).pack(side=tk.RIGHT)

        ttk.Checkbutton(st, text="会话复用（防 5 次/分限流，推荐开启）", variable=self.var_session_reuse).pack(anchor=tk.W, pady=2)
        ttk.Checkbutton(st, text="自动映射 claude-* 模型名到默认模型", variable=self.var_auto_map).pack(anchor=tk.W, pady=2)
        ttk.Checkbutton(st, text="图片模态透传（绕过白名单，直接发图给上游）", variable=self.var_pass_through_images).pack(anchor=tk.W, pady=2)
        ttk.Checkbutton(st, text="打开软件时自动启动服务", variable=self.var_auto_start, command=self._save_auto_start).pack(anchor=tk.W, pady=2)
        ttk.Checkbutton(
            st,
            text="开机自动启动（Windows 启动项）",
            variable=self.var_launch_at_login,
            command=self._on_toggle_launch_at_login,
        ).pack(anchor=tk.W, pady=2)

        row_save = ttk.Frame(st)
        row_save.pack(fill=tk.X, pady=(8, 0))
        ttk.Button(row_save, text="保存并重启服务", command=self.save_and_restart).pack(side=tk.RIGHT)

        # Log Pane
        log_frame = ttk.Labelframe(outer, text="运行日志", style="Section.TLabelframe", padding=8)
        log_frame.pack(fill=tk.BOTH, expand=True)

        self.txt_log = scrolledtext.ScrolledText(log_frame, height=8, font=("Consolas", 9), state=tk.DISABLED, wrap=tk.WORD)
        self.txt_log.pack(fill=tk.BOTH, expand=True)

        ttk.Button(log_frame, text="清空日志", command=self.clear_log).pack(anchor=tk.E, pady=(4, 0))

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
