param(
    [string]$Dotnet = "dotnet",
    [string]$SevenZip = "",
    [string]$Configuration = "Release",
    [string]$Runtime = "win-x64",
    [string]$Platform = "x64"
)

$ErrorActionPreference = "Stop"
# Windows PowerShell 5.1 会把原生命令写入 stderr 的正常日志（PyInstaller、uv、git 等）
# 当成 NativeCommandError 抛异常，导致脚本在外部工具真正失败前就中止。外部命令的成败
# 一律用 $LASTEXITCODE 判断，因此这里只让非终止错误不中断。
if ($PSVersionTable.PSVersion.Major -lt 7) {
    $PSNativeCommandUseErrorActionPreference = $false
    $ErrorActionPreference = "Continue"
}
$RootDir = Split-Path -Parent $PSScriptRoot
Set-Location $RootDir

$Py = Join-Path $RootDir ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    throw "Missing .venv Python. Run 'uv sync' in the repo root first."
}
if (-not (Test-Path (Join-Path $RootDir "winui\DevEco2API\DevEco2API.csproj"))) {
    throw "Missing WinUI 3 project: winui\DevEco2API\DevEco2API.csproj"
}

Write-Host "==> 1/4 Building headless Python backend (PyInstaller onedir)..."
& $Py -m PyInstaller `
    --noconfirm `
    --clean `
    --onedir `
    --console `
    --name "DevEco2API-Backend" `
    --paths "$RootDir" `
    --collect-all "deveco2api" `
    --collect-submodules "uvicorn" `
    --collect-submodules "fastapi" `
    --collect-submodules "starlette" `
    --collect-submodules "anyio" `
    --hidden-import "uvicorn.logging" `
    --hidden-import "uvicorn.loops" `
    --hidden-import "uvicorn.loops.auto" `
    --hidden-import "uvicorn.protocols" `
    --hidden-import "uvicorn.protocols.http" `
    --hidden-import "uvicorn.protocols.http.auto" `
    --hidden-import "uvicorn.protocols.websockets" `
    --hidden-import "uvicorn.protocols.websockets.auto" `
    --hidden-import "uvicorn.lifespan" `
    --hidden-import "uvicorn.lifespan.on" `
    --hidden-import "httpx" `
    --hidden-import "httpcore" `
    --hidden-import "requests" `
    --hidden-import "tomli_w" `
    --hidden-import "tomllib" `
    --hidden-import "colorlog" `
    --hidden-import "pydantic" `
    --hidden-import "deveco2api" `
    --hidden-import "deveco2api.anthropic" `
    --hidden-import "deveco2api.auth" `
    --hidden-import "deveco2api.config" `
    --hidden-import "deveco2api.id" `
    --hidden-import "deveco2api.logger" `
    --hidden-import "deveco2api.proxy" `
    "$RootDir\main.py"
if ($LASTEXITCODE -ne 0) { throw "Backend build failed (exit $LASTEXITCODE)" }
if (-not (Test-Path (Join-Path $RootDir "dist\DevEco2API-Backend\DevEco2API-Backend.exe"))) {
    throw "Backend EXE missing after build"
}

Write-Host "==> 2/4 Publishing WinUI 3 app (self-contained $Runtime)..."
$PublishDir = Join-Path $RootDir "dist\DevEco2API-WinUI3"
if (Test-Path $PublishDir) { Remove-Item -Recurse -Force $PublishDir }
& $Dotnet publish (Join-Path $RootDir "winui\DevEco2API\DevEco2API.csproj") `
    -c $Configuration `
    -r $Runtime `
    --self-contained true `
    -p:Platform=$Platform `
    -p:WindowsAppSDKSelfContained=true `
    -o $PublishDir
if ($LASTEXITCODE -ne 0) { throw "WinUI publish failed (exit $LASTEXITCODE)" }
if (-not (Test-Path (Join-Path $PublishDir "DevEco2API.exe"))) {
    throw "WinUI EXE missing after publish"
}
# dotnet publish can omit the XAML compiled resources (App.xbf / MainWindow.xbf / *.pri)
# for unpackaged WinUI 3 apps. They exist in the regular build output; copy the complete
# build output over the publish folder so the packaged app can actually launch.
$BinDir = Join-Path $RootDir "winui\DevEco2API\bin\$Platform\$Configuration\net8.0-windows10.0.19041.0\$Runtime"
if (-not (Test-Path (Join-Path $BinDir "App.xbf"))) {
    throw "Missing XAML build resources in $BinDir"
}
Copy-Item (Join-Path $BinDir "*") $PublishDir -Recurse -Force

# Drop unused localization satellites (keep en-US + zh-CN) and debugger-only runtime files.
# They are not needed by the app and noticeably reduce the downloadable payload.
$KeepLocales = @("zh-CN", "en-US")
Get-ChildItem $PublishDir -Directory | Where-Object {
    $_.Name -match '^[a-z]{2,3}-[A-Za-z]{2,4}$' -and ($KeepLocales -notcontains $_.Name)
} | Remove-Item -Recurse -Force
foreach ($Name in @("mscordbi.dll", "Microsoft.DiaSymReader.Native.amd64.dll", "mscordaccore.dll")) {
    $Path = Join-Path $PublishDir $Name
    if (Test-Path $Path) { Remove-Item -Force $Path }
}
Get-ChildItem $PublishDir -Filter "mscordaccore_*.dll" -File -ErrorAction SilentlyContinue | Remove-Item -Force

Write-Host "==> 3/4 Adding bundled backend and docs..."
$BackendDst = Join-Path $PublishDir "backend"
if (Test-Path $BackendDst) { Remove-Item -Recurse -Force $BackendDst }
Copy-Item -Recurse -Force (Join-Path $RootDir "dist\DevEco2API-Backend") $BackendDst
Get-ChildItem $PublishDir -Filter *.pdb -Recurse -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
$ReadmeText = @"
DevEco2API - WinUI 3 Windows 测试版
==================================

1. 解压本压缩包到一个固定文件夹（不要直接在压缩包里运行）。
2. 双击 DevEco2API.exe 启动。首次启动会自动部署内置的本地网关后端。
3. 配置保存在 %APPDATA%\DevEco2API\config.toml，直接复用旧版本（含 Tkinter 版）的配置与登录态，不会覆盖已有 token。
4. 若 SmartScreen 提示“未知发布者”，这是未签名测试包，请核对 Release 的 SHA256 后选择“更多信息 -> 仍要运行”。

说明：
- DevEco2API.exe 是 WinUI 3 (Windows App SDK) 前端；backend 文件夹是内置的 Python 网关后端（无需用户安装 Python）。
- 本包为自包含构建，不需要预先安装 .NET 运行时或 Windows App Runtime。
- 发图片前请确认：DevEco2API 中开启“图片模态透传”并保存；同时 DeepSeek Harness 的 devco 模型配置中声明 input: [text, image]（可运行 scripts/configure_dsh_image_input.py 自动补全）。
"@
[System.IO.File]::WriteAllText((Join-Path $PublishDir "使用说明.txt"), $ReadmeText, (New-Object System.Text.UTF8Encoding($true)))

Write-Host "==> 4/4 Creating ZIP..."
$ZipPath = Join-Path $RootDir "dist\DevEco2API-WinUI3-Windows-x64.zip"
if (Test-Path $ZipPath) { Remove-Item -Force $ZipPath }
# Build the ZIP with Python's zipfile so entry names use forward slashes (spec-compliant;
# Windows PowerShell's ZipFile API writes backslashes, which makes `unzip` warn/fail).
$ZipCode = "import sys, zipfile; from pathlib import Path; src=Path(sys.argv[1]); dst=Path(sys.argv[2]); z=zipfile.ZipFile(dst,'w',zipfile.ZIP_DEFLATED,compresslevel=6); [z.write(p, p.relative_to(src).as_posix()) for p in sorted(src.rglob('*')) if p.is_file()]; z.close()"
& $Py -c $ZipCode $PublishDir $ZipPath
if ($LASTEXITCODE -ne 0) { throw "ZIP creation failed (exit $LASTEXITCODE)" }
if (-not (Test-Path $ZipPath)) { throw "ZIP missing after build" }
$Hash = (Get-FileHash $ZipPath -Algorithm SHA256).Hash.ToLower()
Write-Host ""
Write-Host "Done: $ZipPath"
Write-Host "SHA256: $Hash"

# Also build the single-file one-click EXE wrapping a solid LZMA2 payload of the publish folder.
& (Join-Path $PSScriptRoot "build_winui_oneclick.ps1") -Dotnet $Dotnet -SevenZip $SevenZip
if ($LASTEXITCODE -ne 0) { throw "One-click EXE build failed (exit $LASTEXITCODE)" }
