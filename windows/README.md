# DevEco2API Windows 版说明

本分支 `feat/windows-support` 为 Windows 提供与 macOS 版功能对齐的桌面端（基于 Python 标准库 `tkinter` + 内嵌 `uvicorn` 线程，零额外 GUI 运行时依赖）。

## 功能
- 一键启停本地 OpenAI & Anthropic 兼容网关（默认 `http://127.0.0.1:10102`）
- ccswitch 连接信息区：一键复制 **Base URL**、**API Key**（可随机生成）、**默认模型**（支持刷新 `/v1/models` 下拉选择）
- 华为账号 OAuth 登录与状态展示
- 代理设置：端口、`session_reuse`、`auto_map_claude_models`、打开软件自动启动服务、**开机自动启动**（写入当前用户注册表 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`）
- 实时运行日志
- 配置文件持久化在 `%APPDATA%\DevEco2API\config.toml`

## 方式一：直接从源码运行（Windows PowerShell）
```powershell
uv sync
uv run python windows\deveco2api_gui.py
```

## 方式二：打包成单文件 `DevEco2API.exe`
```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_windows_exe.ps1
```
产物位于 `dist\DevEco2API.exe`，内置 `windows\AppIcon.ico` 图标，双击即可运行。
