# DevEco2API Windows 版说明（WinUI 3）

Windows 端已统一使用 **WinUI 3（Windows App SDK）** 现代界面；旧版 Tkinter 界面已移除，不再随仓库或 Release 发布。

## 系统要求

- **最低**：Windows 10 1809（`10.0.17763`）x64
- **推荐**：Windows 11（云母/亚克力等 Fluent 效果完整）
- 不支持 Windows 7/8、32 位或 ARM64 构建（当前仅发布 `win-x64`）
- 无需安装 Python、.NET 运行时或 Windows App Runtime：发布包已自包含

## 功能

- 一键启停本地 OpenAI & Anthropic 兼容网关（默认 `http://127.0.0.1:10102`）
- 云母（Mica）背景 + 半透明白色卡片 + 自定义融合标题栏；大圆角卡片（22）、圆角按钮（12）与输入框（11），标题栏不显示版本号
- ccswitch 连接信息区：一键复制 **Base URL**、**API Key**（可随机生成）、**默认模型**（圆角下拉框和单个居中箭头从启动起始终可见；刷新前展开显示当前模型，刷新 `/v1/models` 后选择上游模型，仍可在输入框手动编辑）
- 用量额度区：展示剩余比例、已用/总量、重置时间，并支持手动刷新；仅展示状态，不暴露任何 token
- 本次运行用量：统计已转发请求及上游已上报、未上报用量，只展示统计，不暴露任何 token
- 华为账号 OAuth 登录 / 重新登录（`main.py --force-login`）与状态展示
- 代理设置：端口（数字居中显示）、会话复用、自动映射 claude-* 模型、图片模态透传、启动时自动启动服务、开机自动启动（HKCU Run）
- 可折叠运行日志（等宽字体、可选中复制、自动滚底、清空）
- 配置文件保存在 `%APPDATA%\DevEco2API\config.toml`，与旧版 Tkinter 直接共用；`ui_prefs.json` 保存自动启动与协议模式
- 小窗口与高 DPI：整页 ScrollViewer 支持滚轮/触摸板，最小窗口约 500×560 逻辑像素，窄宽度下文本折行与输入区自适应；关闭窗口会结束后端进程

## 架构

- `winui/DevEco2API/`：C# / .NET 8 + WinUI 3（Windows App SDK 1.8，仅引用 `Microsoft.WindowsAppSDK.WinUI` 组件包）前端；使用 NuGet `Tomlyn` 读取/校验配置。
- `backend/DevEco2API-Backend.exe`：随包附带的无头 Python 网关后端（PyInstaller onedir 打包 `main.py`，内置 FastAPI / uvicorn 代理核心）；由 WinUI 前端管理启动、停止、日志采集与登录子进程。
- `winui/DevEco2API.Launcher/`：单文件一键启动器（.NET 8 裁剪单文件，内嵌 7-Zip LZMA2 固体压缩载荷与内置 `7zr.exe`）。
  - 首次启动把完整发布目录解压到 `%LOCALAPPDATA%\DevEco2API\WinUI3\app\`，之后直接复用；升级时原地替换该稳定目录，因此开机自启路径无需变化。
  - 若升级时旧版本仍在运行，会临时从版本化目录启动，下次正常启动再回落到稳定 `app\` 目录。
  - 约 62 MB；旧版 109.5 MB → 62.1 MB。

## 配置与升级安全

- **只更新界面可编辑字段**：端口、API Key、默认模型、`session_reuse`、`auto_map_claude_models`、`pass_through_images`。保存前会重新读取磁盘上最新的 `config.toml`，只对这几个 TOML 键做文本级替换并校验后原子写回；`[deveco.auth]`（token）、`model_aliases`、`thinking_models`、`vision_models` 等字段逐字节保留。
- **保存前先停后端**：让后端的 token 刷新先落盘，避免后端刚写入的新 token 被 UI 内存旧值覆盖。
- **配置损坏只读保护**：如果 `config.toml` 解析失败，WinUI 进入只读模式并弹窗提示，禁用保存/启动/登录/自启等操作，绝不覆盖原文件。请修复该文件，或备份后删除并重启 DevEco2API。
- **图片模态透传生效方式**：勾选后点击“保存并重启服务”写入并向后端重启才会生效（界面已有提示，日志会打印 `pass_through_images` 值）。
- **开机自启**：注册表项 `HKCU\Software\Microsoft\Windows\CurrentVersion\Run\DevEco2API` 的值为当前界面主程序路径（带引号，支持含空格/中文路径）；ZIP 版移动目录后再次启动会自动更新路径。
- **从旧版 Tkinter 升级**：退出旧程序避免端口冲突，直接运行新的 `DevEco2API-Windows.exe` 或 ZIP 版 `DevEco2API.exe`；已有 `%APPDATA%\DevEco2API\config.toml` 和登录态直接复用，无需重新登录。旧快捷方式可替换或删除；旧安装文件无需卸载。

## 构建与发布

前置条件：.NET 8 SDK（`dotnet`）、Python 3.13 + PyInstaller 6.22.3（项目 `.venv`，可用 `uv sync` 与 `uv pip install pyinstaller==6.22.3` 准备）。

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_winui_release.ps1 -Dotnet "C:\Program Files\dotnet\dotnet.exe"
# 产物：
#   dist\DevEco2API-WinUI3\                   （解压即用的 WinUI 3 目录）
#   dist\DevEco2API-WinUI3-Windows-x64.zip
#   dist\DevEco2API-Windows.exe
#   dist\DevEco2API-Backend\                  （无头后端，会被放入 zip 的 backend\）
```

- 仅重建单文件 EXE（需先有 zip）：`powershell -ExecutionPolicy Bypass -File scripts\build_winui_oneclick.ps1 -Dotnet "C:\Program Files\dotnet\dotnet.exe"`
- 构建脚本会自动从 7-zip.org 下载 7-Zip 26.04 `7zr.exe` 到 `.build-tools\` 并校验固定 SHA256：`256feca8e274e5da655e2a284fabafd9f554365eb164862089dacd4e8276d282`；不匹配则构建失败。需要升级 7-Zip 时请显式更新脚本中的期望哈希。
- `dotnet publish` 对非打包 WinUI 3 项目可能不复制 `App.xbf` / `MainWindow.xbf` / `DevEco2API.pri`；`build_winui_release.ps1` 已用完整 build 输出覆盖 publish 目录来规避此问题。
- `.github/workflows/build.yml` 仅保留 macOS 与 Windows（WinUI 3）两项构建，Windows 任务固定 PyInstaller 版本并上传 ZIP + `DevEco2API-Windows.exe`。

版本号以仓库根目录 [pyproject.toml](../pyproject.toml) 的 `[project].version` 为准，macOS 的 `CFBundleShortVersionString` / `CFBundleVersion` 与 Windows 启动器项目的 `Version` 保持相同，当前为 `1.2.3`。

## 回归测试

```powershell
# DSH 图片能力配置修复脚本（离线）
.venv\Scripts\python.exe -m unittest tests.test_dsh_config_patch -v
# 代理层离线测试
.venv\Scripts\python.exe test_anthropic.py
.venv\Scripts\python.exe test_mock_upstream.py
.venv\Scripts\python.exe test_login_relay.py
```

WinUI 前端的手动验收清单：独立目录首次/二次启动 `DevEco2API-Windows.exe`、端口文字居中、保存设置保留 token、损坏配置只读、开机自启路径与引号（含中文/空格路径）、服务启停与日志、关闭窗口后后端退出。
