param(
    [string]$Dotnet = "dotnet",
    [string]$SevenZip = ""
)

# Build a single one-click EXE for the WinUI 3 app.
# Prerequisite: the published folder dist\DevEco2API-WinUI3 from scripts\build_winui_release.ps1.
$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $PSScriptRoot
Set-Location $RootDir

$PublishDir = Join-Path $RootDir "dist\DevEco2API-WinUI3"
if (-not (Test-Path (Join-Path $PublishDir "DevEco2API.exe"))) {
    throw "Missing published WinUI folder. Run scripts\build_winui_release.ps1 first."
}
$LauncherProject = Join-Path $RootDir "winui\DevEco2API.Launcher\DevEco2API.Launcher.csproj"
if (-not (Test-Path $LauncherProject)) {
    throw "Missing launcher project: $LauncherProject"
}

# Resolve 7zr.exe (small console 7-Zip; used to create/extract the solid LZMA2 payload).
if (-not $SevenZip) {
    if ($env:DEVECO2API_7ZR) {
        $SevenZip = $env:DEVECO2API_7ZR
    } elseif (Test-Path (Join-Path $RootDir ".build-tools\7zr.exe")) {
        $SevenZip = Join-Path $RootDir ".build-tools\7zr.exe"
    } else {
        $ToolsDir = Join-Path $RootDir ".build-tools"
        New-Item -ItemType Directory -Force -Path $ToolsDir | Out-Null
        $SevenZip = Join-Path $ToolsDir "7zr.exe"
        Write-Host "==> Downloading 7zr.exe from 7-zip.org ..."
        Invoke-WebRequest -UseBasicParsing -Uri "https://www.7-zip.org/a/7zr.exe" -OutFile $SevenZip
    }
}
if (-not (Test-Path $SevenZip)) { throw "7zr.exe not found: $SevenZip" }

Write-Host "==> Compressing publish folder with 7-Zip LZMA2 (solid, max)..."
$LauncherDir = Join-Path $RootDir "winui\DevEco2API.Launcher"
$Payload = Join-Path $LauncherDir "payload.7z"
if (Test-Path $Payload) { Remove-Item -Force $Payload }
Push-Location $PublishDir
try {
    & $SevenZip a -t7z -mx=9 -ms=on -mmt=on -bso0 -bsp0 $Payload .
    if ($LASTEXITCODE -ne 0) { throw "7zr compression failed (exit $LASTEXITCODE)" }
} finally {
    Pop-Location
}
if (-not (Test-Path $Payload)) { throw "payload.7z missing after compression" }
Copy-Item -Force $SevenZip (Join-Path $LauncherDir "7zr.exe")
$PayloadMB = [Math]::Round((Get-Item $Payload).Length / 1MB, 1)
Write-Host "    payload.7z = $PayloadMB MB"

$OutDir = Join-Path $RootDir "dist\winui-oneclick-publish"
if (Test-Path $OutDir) { Remove-Item -Recurse -Force $OutDir }

Write-Host "==> Building one-click WinUI 3 launcher (single self-contained EXE)..."
& $Dotnet publish $LauncherProject `
    -c Release `
    -r win-x64 `
    --self-contained true `
    -p:PublishSingleFile=true `
    -p:IncludeNativeLibrariesForSelfExtract=true `
    -p:EnableCompressionInSingleFile=true `
    -p:PublishTrimmed=true `
    -o $OutDir
if ($LASTEXITCODE -ne 0) { throw "Launcher publish failed (exit $LASTEXITCODE)" }

$BuiltExe = Join-Path $OutDir "DevEco2API-WinUI3-OneClick.exe"
if (-not (Test-Path $BuiltExe)) { throw "Launcher EXE missing after publish: $BuiltExe" }
$FinalExe = Join-Path $RootDir "dist\DevEco2API-WinUI3-OneClick.exe"
Copy-Item -Force $BuiltExe $FinalExe
$Hash = (Get-FileHash $FinalExe -Algorithm SHA256).Hash.ToLower()
$SizeMB = [Math]::Round((Get-Item $FinalExe).Length / 1MB, 1)

Write-Host ""
Write-Host "Done: $FinalExe ($SizeMB MB)"
Write-Host "SHA256: $Hash"
