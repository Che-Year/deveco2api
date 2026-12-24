$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $PSScriptRoot
Set-Location $RootDir

Write-Host "==> 1/4 检查/安装依赖 (uv sync + pyinstaller)"
uv sync
uv pip install pyinstaller

Write-Host "==> 2/4 使用 PyInstaller 打包单文件 Windows GUI (dist\DevEco2API.exe)"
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
    --paths "$RootDir" `
    --paths "$RootDir\windows" `
    @IconArg `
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
    --hidden-import "ui_widgets" `
    "$RootDir\windows\deveco2api_gui.py"

Write-Host "==> 3/4 校验 exe 内是否已打包 deveco2api 模块"
$CheckScript = @"
from PyInstaller.archive.readers import CArchiveReader
arch = CArchiveReader(r'$RootDir\dist\DevEco2API.exe')
pyz = arch.open_embedded_archive('PYZ.pyz')
names = set(pyz.toc.keys())
required = ['deveco2api', 'deveco2api.anthropic', 'deveco2api.auth', 'deveco2api.config', 'deveco2api.proxy', 'ui_widgets']
missing = [m for m in required if m not in names]
if missing:
    raise SystemExit(f'MISSING MODULES IN EXE: {missing}')
print(f'Verified {len(required)} deveco2api modules inside DevEco2API.exe (total PYZ modules: {len(names)})')
"@
uv run python -c $CheckScript

Write-Host ""
Write-Host "==> 4/4 打包完成: $RootDir\dist\DevEco2API.exe"
Write-Host "双击运行即可；配置文件保存在 %APPDATA%\DevEco2API\config.toml"
