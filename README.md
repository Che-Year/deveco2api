> [!CAUTION]
> **风险提示 / 免责声明**：本项目**未经官方验证是否存在封号、限流或风控风险**，仅供个人学习与技术研究使用。使用前请自行评估相关服务条款与账号安全风险，因使用本项目导致的任何账号封禁、配额损失或其他后果由使用者自行承担。

# DevEco2API Desktop

把华为 **DevEco Code** 的云端对话能力封装为兼容 **Anthropic Messages API (`/v1/messages`)** 与 **OpenAI Chat Completions API (`/v1/chat/completions`)** 的本地网关，并提供原生 **macOS** / **Windows** 桌面应用，方便直接复制到 **ccswitch** 中路由给 **Claude Code** 等工具使用。

## 项目来源与致谢

本项目基于以下开源项目二次开发（Fork 链路）：

1. 原始项目：[XxxXTeam/deveco2api](https://github.com/XxxXTeam/deveco2api)
2. 上游 Fork：[misakano7545/deveco2api](https://github.com/misakano7545/deveco2api)

本仓库在以上项目基础上新增了：
- **Anthropic Messages API 兼容层**（`POST /v1/messages`、`POST /v1/messages/count_tokens`、`x-api-key` + `Bearer` 双鉴权）
- **流式 Usage / 缓存字段透传**（`input_tokens`、`cache_read_input_tokens`、`cache_creation_input_tokens`、`output_tokens`）
- **协议模式一键切换**：Anthropic 兼容（不带 `/v1`） / OpenAI 兼容（自动补 `/v1`）
- **默认适配 `DeepSeek-V4.1-Flash-1017`**（上游实测 1M 上下文 / 128K 输出，默认加入 `thinking_models` 自动剥离思维链）
- **`/v1/models` 元数据透传**：透传上游 `context_window`、`max_output_tokens`、`thinking_mode`、`tool_call_mode`
- **macOS 原生 SwiftUI 桌面端**（内置服务开关、菜单栏常驻、开机自启、定制图标、`.dmg` 打包）
- **Windows 桌面端**（Tkinter + 内嵌 `uvicorn` 线程，支持 PyInstaller 单文件 `.exe` 打包、注册表开机自启；界面重制为与 macOS SwiftUI 版一致的卡片式设计：浅灰分组背景、白色圆角卡片、分段协议选择器、macOS 风格开关/复选框/圆角输入框、可折叠日志；高 DPI 自适应、小窗口整页滚轮滚动与窄窗口重排）
- **跨平台端口占用检测修复**（Linux `98` / macOS `48` / Windows `10048`）

## 下载与快速使用

![Windows 新版界面（与 macOS SwiftUI 版对齐）](docs/windows-ui.png)

前往本仓库 [Releases](../../releases/latest) 页面下载：
- **Windows**：`DevEco2API-Windows.exe`（单文件测试版，已包含小窗口整页滚轮滚动、高 DPI 自适应与窄窗口重排修复）
- **macOS**：`DevEco2API-macOS.dmg`（若当前 Release 提供；打开后拖入 `Applications`）

### 配合 ccswitch + Claude Code 使用

1. 打开 **DevEco2API**，点击 **「登录华为账号」** 在浏览器完成 OAuth 授权。
2. 登录后点击 **「刷新上游模型」**，确认当前模型（默认 `DeepSeek-V4.1-Flash-1017`）。
3. 在「兼容协议」中选择：
   - **Anthropic 兼容**：Base URL 为 `http://127.0.0.1:10102`（Claude Code / ccswitch 自动请求 `/v1/messages`）
   - **OpenAI 兼容**：Base URL 为 `http://127.0.0.1:10102/v1`（已自动补上 `/v1`，客户端请求 `/v1/chat/completions`）
4. 点击 **复制** 将请求地址与 API Key 粘贴到 ccswitch 的自定义供应商配置中即可使用。

> **关于 400k / 1M 上下文显示**：华为 DevEco 上游 `DeepSeek-V4.1-Flash-1017` 实际返回 `context_window = 1048576`（1M）、`output = 131072`（128K）。若客户端（如 betterclaudecodecli / Claude Code）进度条仍显示 `400k`，通常是客户端前端按模型名写死的默认值，不会截断代理层请求；可在客户端或 ccswitch 中手动调整上下文上限。

## 配置文件说明

桌面端会自动在以下位置创建并维护 `config.toml`：
- **macOS**：`~/Library/Application Support/DevEco2API/config.toml`
- **Windows**：`%APPDATA%\DevEco2API\config.toml`

关键配置项（完整示例见 [config.example.toml](config.example.toml)）：

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `server.port` | `10102` | 本地网关监听端口 |
| `server.api_key` | `sk-deveco2api` | 本地 API 访问密钥（同时支持 `x-api-key` 与 `Bearer`） |
| `deveco.model` | `DeepSeek-V4.1-Flash-1017` | 默认转发模型 |
| `deveco.session_reuse` | `true` | 复用上游会话，避免新建会话约 5 次/分钟限流 |
| `deveco.auto_map_claude_models` | `true` | 将 Anthropic `claude-*` 模型名自动映射到 `deveco.model` |
| `deveco.thinking_models` | `["DeepSeek-V4.1-Flash-1017", "GLM-5.3"]` | 流式自动剥离 `<think>...</think>` 到思维链字段 |
| `deveco.keepalive_hours` | `6` | 后台定时刷新 `access_token` 间隔（小时） |

## 命令行运行与自行打包

### 直接运行后端（CLI）

```bash
uv sync
uv run main.py --lazy-auth
# 仅登录华为账号
uv run main.py --login
```

### 打包 macOS（APP + DMG）

```bash
chmod +x scripts/build_mac_app.sh
./scripts/build_mac_app.sh
# 产物：dist/DevEco2API.app 与 dist/DevEco2API-macOS.dmg
```

> 注意：在他人机器上直接运行打包好的 `.app` 时，请确保本机具备 Python 3.13 环境与依赖（或通过本仓库源码运行 `scripts/build_mac_app.sh` 重新打包）。

### 打包 Windows（EXE）

在 Windows PowerShell 中运行：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_windows_exe.ps1
# 产物：dist\DevEco2API.exe
```

也可以通过 GitHub Actions（`.github/workflows/build.yml`）在推送 `v*` 标签或手动触发时自动构建 macOS `.dmg` 与 Windows `.exe`。

## 接口列表

- `GET /health`：健康检查
- `GET /api/status`：桌面端运行与登录状态（不返回任何 token）
- `GET /v1/models`：拉取上游可用模型及上下文/输出窗口元数据
- `POST /v1/messages`：Anthropic Messages API 兼容（流式 SSE / 非流式）
- `POST /v1/messages/count_tokens`：近似输入 token 估算
- `POST /v1/chat/completions`：OpenAI Chat Completions API 兼容（流式 SSE / 非流式）

## 测试

```bash
.venv/bin/python test_anthropic.py
.venv/bin/python test_mock_upstream.py

# Windows 桌面端：小窗口滚动 / 高 DPI / 响应式布局回归测试（需要桌面会话）
.venv\Scripts\python.exe -m unittest tests.test_windows_gui -v
```

## 开源许可证

由于本项目 Fork 自采用 **GNU Affero General Public License v3.0 (AGPL-3.0)** 许可的 [XxxXTeam/deveco2api](https://github.com/XxxXTeam/deveco2api) / [misakano7545/deveco2api](https://github.com/misakano7545/deveco2api)，本仓库继续遵循 **AGPL-3.0** 协议开源，完整条款见 [LICENSE](LICENSE)。
