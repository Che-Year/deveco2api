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
- **默认适配 `DeepSeek-V4.1-Flash-1214`**（上游实测 1M 上下文 / 128K 输出，默认加入 `thinking_models` 自动剥离思维链）
- **`/v1/models` 元数据透传**：透传上游 `context_window`、`max_output_tokens`、`thinking_mode`、`tool_call_mode`
- **macOS 原生 SwiftUI 桌面端**（内置服务开关、菜单栏常驻、开机自启、定制图标、`.dmg` 打包）
- **Windows 桌面端（WinUI 3）**：基于 Windows App SDK / WinUI 3 的现代极简界面（云母背景、大圆角卡片、圆角输入框与按钮、胶囊状态、Fluent 图标），自包含打包无需预装 .NET 运行时或 Windows App Runtime；内置无头 Python 网关后端，由 WinUI 3 前端管理启停/登录/日志/配置；保留高 DPI 自适应、小窗口整页滚动与窄窗口重排。Windows 端已统一为 WinUI 3，原 Tkinter 界面不再随仓库发布。
- **跨平台端口占用检测修复**（Linux `98` / macOS `48` / Windows `10048`）

## 下载与快速使用

![Windows WinUI 3 新版界面](docs/windows-ui-winui3.png)

前往本仓库 [Releases](../../releases/latest) 页面下载：
- **Windows（WinUI 3，一键启动 EXE，推荐）**：`DevEco2API-WinUI3-OneClick.exe`（约 62 MB，**单个 exe，双击即用**，无需解压、无需安装 Python / .NET / Windows App Runtime）
- **Windows（WinUI 3，免安装 ZIP）**：`DevEco2API-WinUI3-Windows-x64.zip`（解压后双击 `DevEco2API.exe`）
- **macOS**：`DevEco2API-macOS.dmg`（若当前 Release 提供；打开后拖入 `Applications`）

> **Windows 系统要求（WinUI 3 版）**：Windows 10 1809（`10.0.17763`）及以上 x64；推荐 Windows 11（云母/亚克力效果完整）。不支持 ARM64 或 32 位 Windows。
>
> **一键 EXE 说明**：`DevEco2API-WinUI3-OneClick.exe` 内嵌完整 WinUI 3 前端和内置后端（采用 7-Zip LZMA2 固体压缩，并内置 7zr 解压组件，不依赖系统安装 7-Zip）。首次双击会解压到 `%LOCALAPPDATA%\DevEco2API\WinUI3\app\`（约几秒，升级时原地替换该目录），随后自动启动；之后的启动直接复用缓存、立即打开。配置始终保存在 `%APPDATA%\DevEco2API\config.toml`，与旧版共用。

### 从旧版（Tkinter）升级

- Windows 端自 v1.2.1 起统一使用 **WinUI 3**；旧版 Tkinter 单文件 `DevEco2API.exe` 不再由新 Release 或 CI 构建发布（历史 Release 仅作归档）。
- **已有配置与登录态继续有效**：WinUI 版直接复用 `%APPDATA%\DevEco2API\config.toml` 和 `ui_prefs.json`，端口、API Key、模型、token、模型白名单等全部保留，无需重新登录或重新导入配置。
- **升级步骤**：退出正在运行的旧版 Tkinter 程序（避免占用同一端口）→ 运行新的 `DevEco2API-WinUI3-OneClick.exe`（或解压 ZIP 后运行 `DevEco2API.exe`）→ 如桌面/开始菜单中有旧快捷方式，替换或删除即可；无需卸载旧程序文件。
- 保存设置时 WinUI 只更新界面可编辑的字段（端口、API Key、模型、3 个开关），不会覆盖 `[deveco.auth]`、`model_aliases`、`thinking_models`、`vision_models` 等字段，也不会把后端刚写入的新 token 回退成旧值。
- 若 `config.toml` 无法解析，WinUI 会进入**只读模式**并提示修复/备份，原文件和服务都不会被覆盖或启动。
- 开机自启指向当前实际运行的界面主程序路径；一键版使用稳定的 `%LOCALAPPDATA%\DevEco2API\WinUI3\app\DevEco2API.exe`，升级后路径不变；ZIP 版移动目录后再次启动会自动更新路径。

### 配合 ccswitch + Claude Code 使用

1. 打开 **DevEco2API**，点击 **「登录华为账号」** 在浏览器完成 OAuth 授权。
2. 登录后点击 **「刷新上游模型」**，确认当前模型（默认 `DeepSeek-V4.1-Flash-1214`）。
3. 在「兼容协议」中选择：
   - **Anthropic 兼容**：Base URL 为 `http://127.0.0.1:10102`（Claude Code / ccswitch 自动请求 `/v1/messages`）
   - **OpenAI 兼容**：Base URL 为 `http://127.0.0.1:10102/v1`（已自动补上 `/v1`，客户端请求 `/v1/chat/completions`）
4. 点击 **复制** 将请求地址与 API Key 粘贴到 ccswitch 的自定义供应商配置中即可使用。

> **关于 400k / 1M 上下文显示**：华为 DevEco 上游 `DeepSeek-V4.1-Flash-1214` 实际返回 `context_window = 1048576`（1M）、`output = 131072`（128K）。若客户端（如 betterclaudecodecli / Claude Code）进度条仍显示 `400k`，通常是客户端前端按模型名写死的默认值，不会截断代理层请求；可在客户端或 ccswitch 中手动调整上下文上限。

### 在 DeepSeek Harness（DSH）中开启思考

使用 DSH 0.3.0-rc.5 的自定义 `openai-completions` 接口时，在当前配置文件
`$DSH_HOME/profiles/desktop/cordis.patch.yml` 里找到已有的 DeepSeek 模型。
将以下两项加在该模型的 `id` 同级，保留已有的输入、上下文等配置。如果已有 `compat`，合并其中的字段。

```yaml
reasoningEfforts:
  "off": null
  high: high
compat:
  thinkingFormat: deepseek
  maxTokensField: max_tokens
```

重启 DSH，选择该模型的 `high` 档，发送新消息。需要查看折叠的过程时切换至详细视图。
代理将显式开启思考的请求转给 DevEco，并以 `reasoning_content` 返回上游提供的思考内容。
选择 `off` 可关闭思考。开启思考会消耗额外的输出 token，请预留足够的输出额度。

### 在 DeepSeek Harness（DSH）中使用图片

在 Win11 的 DeepSeek Harness 中，如果 DevEco2API 已开启「图片模态透传」却仍提示 **“当前模型不支持图片，请切换支持图片的模型”**，原因不在代理层转发，而在 DSH 的模型能力预检：

- DevEco2API 的 `deveco.pass_through_images` 只控制代理是否把 `image_url` 原样发给上游；
- DSH 会在把图片放进请求之前检查它自己 `cordis.patch.yml` 中该 provider 模型的 `input` 列表。`deveco` provider 的模型如果没写 `input: [text, image]`，DSH 会默认按纯文本模型处理并直接拦截，请求根本不会到 DevEco2API。

需要在 DSH 的 `cordis.patch.yml`（通常为 `$DSH_HOME/profiles/<profile>/cordis.patch.yml`）的 `deveco` provider 下补上图片能力：

```yaml
      deveco:
        apiKeyEnv: DEVECO2API_API_KEY
        api: openai-completions
        baseURL: http://127.0.0.1:10102/v1
        defaultInput: [text, image]
        models:
          - id: DeepSeek-V4.1-Flash-1214
            name: DeepSeek-V4.1-Flash-1214
            contextWindow: 1048576
            maxTokens: 131072
            input: [text, image]
```

也可以直接运行脚本自动补全（只改 `deveco` provider，修改前自动备份，重复运行安全）：

```powershell
.venv\Scripts\python.exe scripts\configure_dsh_image_input.py --config "$env:DSH_HOME\profiles\desktop\cordis.patch.yml"
# 或 --dsh-home <DSH_HOME 目录>
```

保存后重启 DeepSeek Harness（或在模型设置中重新选择一次 `deveco / DeepSeek-V4.1-Flash-1214`），再重新添加图片发送。代理层对 OpenAI `/v1/chat/completions` 与 Anthropic `/v1/messages` 的图片透传均已有回归测试（`test_mock_upstream.py`、`test_anthropic.py`）。

## 请求监控与模型设置

在 macOS 或 Windows 主窗口打开「监控」，选择 7 天或 30 天趋势。按模型和状态筛选请求，选择一行查看详情。首字耗时从请求开始计到首个非空内容增量，生成速度按输出 Token 和生成时长计算。非流式请求及时间不足的记录会缺少这些指标。

今日请求按本地自然日计算，重试计作同一次请求。缓存命中率用完整统计中的缓存读取量除以总输入量。估算值会单独标注。网关会保存最近 30 天汇总和最多 1,000 条明细，仅记录模型、协议、分类状态、时间及用量。可在监控页清空。默认文件为 macOS 的 `~/Library/Application Support/DevEco2API/monitor-history.json` 或 Windows 的 `%APPDATA%\DevEco2API\monitor-history.json`。命令行可用 `--data-dir` 指定目录。

在「模型能力与别名」中查看上游报告的上下文和输出上限、工具和思考能力，以及本地图片配置。未提供的能力显示为未知。编辑别名时检查解析预览，保存后重启网关加载新配置。Anthropic 请求优先匹配显式别名，按目标模型名直接转发，再对未匹配的名称应用默认映射。

工具参数必须是完整的 JSON 对象。非流式参数错误返回 502，已开始的流会发出协议内错误并终止。交错调用按工具分别聚合，校验通过后才结束对应的工具块。

## 配置文件说明

桌面端会自动在以下位置创建并维护 `config.toml`：
- **macOS**：`~/Library/Application Support/DevEco2API/config.toml`
- **Windows**：`%APPDATA%\DevEco2API\config.toml`

关键配置项（完整示例见 [config.example.toml](config.example.toml)）：

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `server.port` | `10102` | 本地网关监听端口 |
| `server.api_key` | `sk-deveco2api` | 本地 API 访问密钥（同时支持 `x-api-key` 与 `Bearer`） |
| `deveco.model` | `DeepSeek-V4.1-Flash-1214` | 默认转发模型 |
| `deveco.session_reuse` | `true` | 复用上游会话，避免新建会话约 5 次/分钟限流 |
| `deveco.auto_map_claude_models` | `true` | 将 Anthropic `claude-*` 模型名自动映射到 `deveco.model` |
| `deveco.thinking_models` | `["DeepSeek-V4.1-Flash-1214", "GLM-5.3"]` | 流式自动剥离 `<think>...</think>` 到思维链字段 |
| `deveco.keepalive_hours` | `6` | 后台定时刷新 `access_token` 间隔（小时） |

## 命令行运行与自行打包

### 直接运行后端（CLI）

```bash
uv sync
uv run main.py --lazy-auth
# 仅登录华为账号
uv run main.py --login
```

### 打包 macOS（APP + DMG，universal2：Intel x86_64 + Apple Silicon arm64）

```bash
chmod +x scripts/build_mac_app.sh
./scripts/build_mac_app.sh
# 产物：dist/DevEco2API.app 与 dist/DevEco2API-macOS.dmg（前端为 x86_64+arm64 universal2）
```

安装包内置 Intel 和 Apple Silicon 各自的 Python 3.13 运行时及依赖。构建时需要 Swift、uv 和 curl。脚本按 uv.lock 安装依赖，检查两套运行时的架构，并用本机架构的内置 Python 运行后端启动检查。

- 仅打包 Intel 运行时可用 `DE2A_BUILD_ARM64=0 ./scripts/build_mac_app.sh`。
- 构建缓存位于 `.cache/macos-intel-python/` 和 `.cache/macos-arm64-python/`。

### 打包 Windows（EXE）

**WinUI 3 版**：需要 Python 3.13 + PyInstaller 6.22.3（项目 `.venv`）以及 .NET 8 SDK。在仓库根目录运行：

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_winui_release.ps1 -Dotnet "C:\Program Files\dotnet\dotnet.exe"
# 产物：
#   dist\DevEco2API-WinUI3\                   （解压即用的 WinUI 3 目录）
#   dist\DevEco2API-WinUI3-Windows-x64.zip    （Release 上传用压缩包）
#   dist\DevEco2API-WinUI3-OneClick.exe       （单文件一键启动 EXE，内嵌发布目录的 7z LZMA2 固体压缩载荷）
#   dist\DevEco2API-Backend\                  （PyInstaller onedir 无头后端，会被放入 zip 的 backend\）
```

该脚本先用 PyInstaller 构建无头 Python 后端，再自包含发布 WinUI 3 前端（仅引用 `Microsoft.WindowsAppSDK.WinUI` 组件包，不再携带未使用的 AI/ML/Widgets/DirectML/ONNX；`WindowsAppSDKSelfContained=true`、`SelfContained=true`），移除未使用的本地化资源与调试文件后把后端、图标与使用说明放入发布目录；最终 zip 解压后直接双击 `DevEco2API.exe` 即可。同时会调用 `scripts\build_winui_oneclick.ps1`（首次自动从 7-zip.org 下载 7zr.exe 到 `.build-tools\`，并校验固定的 SHA256 后才允许嵌入）生成单文件 `dist\DevEco2API-WinUI3-OneClick.exe`（约 62 MB：内嵌 7z LZMA2 载荷 + .NET 单文件裁剪启动器；首启解压到 `%LOCALAPPDATA%\DevEco2API\WinUI3\app\` 并自动启动，后续直接复用）。

也可以通过 GitHub Actions（`.github/workflows/build.yml`）在推送 `v*` 标签或手动触发时自动构建 macOS `.dmg` 与 Windows WinUI 包（ZIP + OneClick EXE，CI 中固定 PyInstaller 版本）。

## 接口列表

- `GET /api/monitor?days=7` 获取今日汇总、趋势和请求明细，支持 `days=30`、`model`、`status`、`offset`、`limit`。
- `DELETE /api/monitor` 清空监控历史。两项接口均沿用网关的 API Key 设置。

- `GET /health`：健康检查
- `GET /api/status`：桌面端运行与登录状态（不返回任何 token）
- `GET /v1/models`：拉取上游可用模型及上下文/输出窗口元数据
- `POST /v1/messages`：Anthropic Messages API 兼容（流式 SSE / 非流式）
- `POST /v1/messages/count_tokens`：近似输入 token 估算
- `POST /v1/chat/completions`：OpenAI Chat Completions API 兼容（流式 SSE / 非流式）

## 测试

```bash
.venv/bin/python -m unittest discover
.venv/bin/python test_anthropic.py
.venv/bin/python test_mock_upstream.py

# DSH 图片能力配置修复脚本测试
.venv\Scripts\python.exe -m unittest tests.test_dsh_config_patch -v
```

## 开源许可证

由于本项目 Fork 自采用 **GNU Affero General Public License v3.0 (AGPL-3.0)** 许可的 [XxxXTeam/deveco2api](https://github.com/XxxXTeam/deveco2api) / [misakano7545/deveco2api](https://github.com/misakano7545/deveco2api)，本仓库继续遵循 **AGPL-3.0** 协议开源，完整条款见 [LICENSE](LICENSE)。
