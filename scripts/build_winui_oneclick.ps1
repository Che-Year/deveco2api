param(
    [string]$Dotnet = "dotnet",
    [string]$SevenZip = ""
)

# Build a single one-click EXE for the WinUI 3 app.
# Output: dist\DevEco2API-Windows.exe; this script keeps its existing filename for compatibility.
# Prerequisite: the published folder dist\DevEco2API-WinUI3 from scripts\build_winui_release.ps1.
$ErrorActionPreference = "Stop"
# 见 build_winui_release.ps1：Windows PowerShell 5.1 会把原生命令的 stderr 日志当成
# 异常抛出，外部命令成败统一用 $LASTEXITCODE 判断。
if ($PSVersionTable.PSVersion.Major -lt 7) {
    $PSNativeCommandUseErrorActionPreference = $false
    $ErrorActionPreference = "Continue"
}
$RootDir = Split-Path -Parent $PSScriptRoot
Set-Location $RootDir

# Pin the exact 7zr.exe (7-Zip 26.04) that is allowed to be embedded and executed on user
# machines. Update this SHA256 deliberately when upgrading 7-Zip.
$Expected7zrSha256 = "256feca8e274e5da655e2a284fabafd9f554365eb164862089dacd4e8276d282"

$PublishDir = Join-Path $RootDir "dist\DevEco2API-WinUI3"
if (-not (Test-Path (Join-Path $PublishDir "DevEco2API.exe"))) {
    throw "Missing published WinUI folder. Run scripts\build_winui_release.ps1 first."
}
$LauncherProject = Join-Path $RootDir "winui\DevEco2API.Launcher\DevEco2API.Launcher.csproj"
if (-not (Test-Path $LauncherProject)) {
    throw "Missing launcher project: $LauncherProject"
}

# Resolve 7zr.exe (small console 7-Zip; used to create/extract the solid LZMA2 payload).
$Downloaded = $false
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
        $Downloaded = $true
    }
}
if (-not (Test-Path $SevenZip)) { throw "7zr.exe not found: $SevenZip" }
$Actual7zrSha256 = (Get-FileHash -Path $SevenZip -Algorithm SHA256).Hash.ToLowerInvariant()
if ($Actual7zrSha256 -ne $Expected7zrSha256) {
    if ($Downloaded) { Remove-Item -Force $SevenZip -ErrorAction SilentlyContinue }
    throw "7zr.exe SHA256 mismatch: expected $Expected7zrSha256, got $Actual7zrSha256. Refusing to embed an unverified binary."
}

Write-Host "==> Compressing publish folder with 7-Zip LZMA2 (solid, max)..."
$LauncherDir = Join-Path $RootDir "winui\DevEco2API.Launcher"
$Payload = Join-Path $LauncherDir "payload.7z"
if (Test-Path $Payload) { Remove-Item -Force $Payload }
# $Payload is an absolute path, so the archive is written outside $PublishDir while cwd is there.
Push-Location $PublishDir
try {
    # Windows PowerShell can mistake a relative dot-directory executable path for a module name.
    # Start the already SHA256-verified compressor via Start-Process; check only its exit code.
    $zipProcess = Start-Process -FilePath $SevenZip -ArgumentList @("a", "-t7z", "-mx=9", "-ms=on", "-mmt=on", "-bso0", "-bsp0", ('"' + $Payload + '"'), ".") -NoNewWindow -PassThru -Wait
    $LASTEXITCODE = $zipProcess.ExitCode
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

$BuiltExe = Join-Path $OutDir "DevEco2API-Windows.exe"
if (-not (Test-Path $BuiltExe)) { throw "Launcher EXE missing after publish: $BuiltExe" }
$FinalExe = Join-Path $RootDir "dist\DevEco2API-Windows.exe"
Copy-Item -Force $BuiltExe $FinalExe
$Hash = (Get-FileHash $FinalExe -Algorithm SHA256).Hash.ToLower()
$SizeMB = [Math]::Round((Get-Item $FinalExe).Length / 1MB, 1)

Write-Host ""
Write-Host "Done: $FinalExe ($SizeMB MB)"
Write-Host "SHA256: $Hash"
