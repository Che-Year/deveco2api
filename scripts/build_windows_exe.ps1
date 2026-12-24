$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $PSScriptRoot
Set-Location $RootDir

Write-Host "==> 1/3 检查/安装依赖 (uv sync + pyinstaller)"
uv sync
uv pip install pyinstaller

Write-Host "==> 2/3 使用 PyInstaller 打包单文件 Windows GUI (dist\DevEco2API.exe)"
$IconArg = @()
if (Test-Path "$RootDir\windows\AppIcon.ico") {
    $IconArg = @("--icon", "$RootDir\windows\AppIcon.ico", "--add-data", "$RootDir\windows\AppIcon.ico;.")
}

uv run pyinstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name "DevEco2API" `
    @IconArg `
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
    --hidden-import "deveco2api.anthropic" `
    --hidden-import "deveco2api.auth" `
    --hidden-import "deveco2api.config" `
    --hidden-import "deveco2api.id" `
    --hidden-import "deveco2api.logger" `
    --hidden-import "deveco2api.proxy" `
    "$RootDir\windows\deveco2api_gui.py"

Write-Host ""
Write-Host "==> 3/3 打包完成: $RootDir\dist\DevEco2API.exe"
Write-Host "双击运行即可；配置文件保存在 %APPDATA%\DevEco2API\config.toml"
