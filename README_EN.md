> [!CAUTION]
> **Risk disclaimer:** This project has not been officially validated for account suspension, rate limiting, or risk-control issues. It is intended only for personal study and technical research. Assess the applicable service terms and account risks before use; you are responsible for any consequences of using it.

[简体中文](README.md) | **English**

# DevEco2API Desktop

Current release: **v1.2.3**.

DevEco2API wraps Huawei **DevEco Code** chat capabilities in a local gateway compatible with the **Anthropic Messages API (`/v1/messages`)** and the **OpenAI Chat Completions API (`/v1/chat/completions`)**. It also provides native **macOS** and **Windows** desktop apps so that clients such as **Claude Code** can route through **ccswitch** to the gateway.

## Origins and acknowledgements

This project builds on the following open-source projects:

1. Original project: [XxxXTeam/deveco2api](https://github.com/XxxXTeam/deveco2api)
2. Upstream fork: [misakano7545/deveco2api](https://github.com/misakano7545/deveco2api)

This repo adds:

- **Anthropic Messages compatibility** — `POST /v1/messages` and `POST /v1/messages/count_tokens`, accepting both `x-api-key` and `Bearer` authentication.
- **Streaming usage and cache metadata passthrough** — `input_tokens`, `cache_read_input_tokens`, `cache_creation_input_tokens`, and `output_tokens`.
- **Desktop usage quota** — the WinUI 3 app can show remaining quota, used/total tokens and reset time, with a manual refresh control. The API does not expose tokens.
- **Per-run usage statistics** — shows requests forwarded in this run and reported versus unreported upstream usage, following the upstream implementation.
- **One-click protocol switching** — Anthropic mode uses no `/v1` suffix; OpenAI mode appends `/v1`.
- **A default model preset of `DeepSeek-V4.1-Flash-1017`** — observed from upstream at a 1M context window and 128K output limit, with the model in `thinking_models` by default for automatic thinking-content extraction.
- **`/v1/models` metadata passthrough** — exposes upstream `context_window`, `max_output_tokens`, `thinking_mode`, and `tool_call_mode`.
- **A native macOS SwiftUI app** — in-app service switch, menu-bar app, launch at login, custom icon, and `.dmg` packaging.
- **A modern Windows app built with WinUI 3 (Windows App SDK)** — Mica backdrop, rounded cards and controls, Fluent icons, and a self-contained frontend that requires neither .NET nor Windows App Runtime. A bundled headless Python backend is managed by the app for service control, login, logs, and settings. The legacy Tkinter UI is no longer shipped.
- **Cross-platform port-in-use detection** — Linux `98`, macOS `48`, Windows `10048`.

## Download and quick start

![DevEco2API on Windows](docs/windows-ui-winui3.png)

Download from the [latest GitHub Release](../../releases/latest):

- **Windows (WinUI 3, single-file quick-start EXE, recommended):** `DevEco2API-Windows.exe` — about 62 MB. It starts in one click; no manual unzip and no separate Python, .NET, or Windows App Runtime installation are required.
- **Windows (WinUI 3, portable ZIP):** `DevEco2API-WinUI3-Windows-x64.zip` — extract it, then run `DevEco2API.exe`.
- **macOS:** `DevEco2API-macOS.dmg` (when included in the Release) — open it and drag the app into `Applications`.

> **Windows requirements:** Windows 10 1809 (`10.0.17763`) or later, x64 only; Windows 11 is recommended for the full Mica/Acrylic appearance. ARM64 and 32-bit Windows are not supported.
>
> **What the quick-start EXE does:** `DevEco2API-Windows.exe` contains the WinUI 3 frontend and headless backend, compressed with 7-Zip LZMA2, plus the required `7zr.exe`. No system 7-Zip installation is needed. The first run extracts a self-contained app to `%LOCALAPPDATA%\DevEco2API\WinUI3\app\` and launches it; later runs reuse the cached app. Settings stay in `%APPDATA%\DevEco2API\config.toml`. Building the EXE does not upload a GitHub Release attachment; add it separately if you want it on the download page.

### Upgrade and configuration safety

- Since **v1.2.1**, the Windows app uses **WinUI 3**. The old Tkinter single-file `DevEco2API.exe` is no longer built for Releases; historical Releases remain an archive.
- **Existing settings and login stay usable.** The WinUI app reuses `%APPDATA%\DevEco2API\config.toml` and `ui_prefs.json`, including port, API key, model, tokens, and model allowlists. No re-login or settings import is required. From v1.2.3 the EXE is named `DevEco2API-Windows.exe`; the installed app path is unchanged.
- **Upgrade steps:** close the running DevEco2API app to avoid sharing the port, start `DevEco2API-Windows.exe` (or the extracted `DevEco2API.exe`), and replace any old shortcut. No uninstaller is required. The EXE is named `DevEco2API-Windows.exe` from v1.2.3; the installed app path is unchanged.
- **Settings preservation:** the UI stages saving while the backend is stopped, then updates only port, API key, model, and the three UI checkboxes in the latest on-disk TOML. It preserves login fields, model aliases, thinking and vision model lists, and other keys. An unparseable config enters read-only mode without overwriting the config or starting the service.
- **Windows model controls:** a rounded selector sits beside the editable model field. Its single centered chevron is always visible, even at startup. Before refreshing, it shows the current model name; after refreshing `/v1/models`, it lists upstream models. Selecting an entry fills the field; manual edits and **Copy** still work. The selector is disabled in read-only mode, and the title bar has no version badge.
- **Startup path:** launch at login tracks the current app executable. The quick-start build uses the stable `%LOCALAPPDATA%\DevEco2API\WinUI3\app\DevEco2API.exe`; if a previous copy is still running during an upgrade, the new launcher can run from a separate cache directory until the next normal launch.
- **Windows packaging note:** a self-contained install needs a stable path if its former directory is deleted. ZIP installs update their login path automatically when moved and launched again.

### Use with ccswitch and Claude Code

1. Start the service and click **Login with Huawei account** to finish OAuth in the browser. Use **Refresh upstream models** after login; the bundled config preset is `DeepSeek-V4.1-Flash-1017`.
2. Select a protocol under the compatibility control:
   - **Anthropic:** base URL `http://127.0.0.1:10102`; Claude Code / ccswitch calls `/v1/messages`.
   - **OpenAI:** base URL `http://127.0.0.1:10102/v1`; clients call `/v1/chat/completions`.
3. Use **Copy** to copy the base URL and API key to a custom provider in ccswitch. A changed model uses the editable field beside the selector; save settings to restart the local service for changes that require it.

> **Context window display:** upstream reports `context_window = 1048576` (1M) and output `131072` (128K) for `DeepSeek-V4.1-Flash-1017`. A client showing `400k` may apply its own per-model default; consult that client's override if needed. The gateway does not enforce a 400k cutoff.

### Sending images through DeepSeek Harness (DSH)

If the service has **image passthrough** enabled but DSH still says the current model does not support images, check DSH's model capability settings as well:

- `deveco.pass_through_images` only controls forwarding of `image_url` content by DevEco2API.
- DSH checks the model's `input` list before forwarding an image. A `deveco` model without `image` in that list is treated as text-only.

For example, configure `deveco` in `cordis.patch.yml` (normally `$DSH_HOME/profiles/<profile>/cordis.patch.yml`):

```yaml
      deveco:
        apiKeyEnv: DEVECO2API_API_KEY
        api: openai-completions
        baseURL: http://127.0.0.1:10102/v1
        defaultInput: [text, image]
        models:
          - id: DeepSeek-V4.1-Flash-1017
            name: DeepSeek-V4.1-Flash-1017
            contextWindow: 1048576
            maxTokens: 131072
            input: [text, image]
```

For a narrow automated edit, run the helper below; it targets only the `deveco` provider and can be run safely again:

```powershell
.venv\Scripts\python.exe scripts\configure_dsh_image_input.py --config "$env:DSH_HOME\profiles\desktop\cordis.patch.yml"
```

Save and restart DSH, then select the configured model again and send an image. The proxy's image passthrough for both protocols has regression tests in `test_mock_upstream.py` and `test_anthropic.py`.

## Configuration

The desktop app creates and maintains the config in:

- **macOS:** `~/Library/Application Support/DevEco2API/config.toml`
- **Windows:** `%APPDATA%\DevEco2API\config.toml`

| Key | Default | Purpose |
|---|---|---|
| `server.port` | `10102` | Local gateway port |
| `server.api_key` | `sk-deveco2api` | Local access key; supports both `x-api-key` and `Bearer` |
| `deveco.model` | `DeepSeek-V4.1-Flash-1017` | Default forwarded model |
| `deveco.session_reuse` | `true` | Reuse the upstream session; creating sessions is rate-limited |
| `deveco.auto_map_claude_models` | `true` | Map `claude-*` names to `deveco.model` for Anthropic requests |
| `deveco.thinking_models` | `["DeepSeek-V4.1-Flash-1017", "GLM-5.3"]` | Strip streaming ` thinking...` content into the reasoning field |
| `deveco.keepalive_hours` | `6` | Background token refresh interval |

See [config.example.toml](config.example.toml) for the full example.

## Run and package from source

### Run the backend

```bash
uv sync
uv run main.py --lazy-auth
# Sign in only:
uv run main.py --login
```

`--lazy-auth` lets the service start without an existing login; sign in from the desktop app or CLI before model discovery or upstream calls.

### macOS app and DMG

```bash
chmod +x scripts/build_mac_app.sh
./scripts/build_mac_app.sh
# dist/DevEco2API.app and dist/DevEco2API-macOS.dmg
```

The packaged app expects Python 3.13 and the project's dependencies on the machine where it runs (or can be rebuilt from source using the script above).

### Windows WinUI 3 app, ZIP, and single-file EXE

Prerequisites: Python 3.13, PyInstaller `6.22.3` (the repository `.venv`), and .NET 8 SDK. From the repository root in PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_winui_release.ps1 -Dotnet "C:\Program Files\dotnet\dotnet.exe"
# dist\
#   DevEco2API-WinUI3\                  self-contained unpacked app
#   DevEco2API-WinUI3-Windows-x64.zip   portable ZIP
#   DevEco2API-Windows.exe              single-file quick-start EXE
#   DevEco2API-Backend\                 headless onedir backend, also placed in the ZIP's backend\
```

The script first builds the Python backend with PyInstaller, then publishes the self-contained WinUI 3 frontend with the backend and documentation. It calls `scripts\build_winui_oneclick.ps1`, which keeps its existing filename for build integrations but outputs `dist\DevEco2API-Windows.exe`. The launcher packs the app with pinned 7-Zip `7zr.exe` only after verifying its SHA-256; the first build downloads it to `.build-tools\`. On first launch, it extracts the app into the stable cache and starts `DevEco2API.exe`; later launches reuse the cache.

The GitHub Actions workflow (`.github/workflows/build.yml`) builds the macOS DMG and Windows ZIP + `DevEco2API-Windows.exe` on `v*` tags or a manual run, and attaches those files to a tag-triggered Release. A manual branch push alone does not publish a Release. The build is unsigned, so verify the published SHA-256 if SmartScreen warns about an unknown publisher.

## HTTP API

- `GET /health` — health probe.
- `GET /api/status` — desktop service and login state; no tokens returned.
- `GET /v1/models` — available upstream models and context/output metadata.
- `POST /v1/messages` — Anthropic-compatible streaming SSE and non-streaming responses.
- `POST /v1/messages/count_tokens` — approximate input-token count.
- `POST /v1/chat/completions` — OpenAI-compatible streaming SSE and non-streaming responses.

## Tests

On Linux/macOS use `.venv/bin/python`; on Windows use `.venv\Scripts\python.exe`:

```bash
.venv/bin/python test_mock_upstream.py
.venv/bin/python test_anthropic.py
.venv/bin/python test_login_relay.py
# DSH image capability configuration helper (offline):
.venv/bin/python -m unittest tests.test_dsh_config_patch -v
```

## License

This fork continues the **GNU Affero General Public License v3.0 (AGPL-3.0)** used by [XxxXTeam/deveco2api](https://github.com/XxxXTeam/deveco2api) and [misakano7545/deveco2api](https://github.com/misakano7545/deveco2api). See [LICENSE](LICENSE) for the full terms.
