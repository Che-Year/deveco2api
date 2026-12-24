param(
    [string]$Dotnet = "dotnet"
)

# Build a single one-click EXE for the WinUI 3 app.
# Prerequisite: dist\DevEco2API-WinUI3-Windows-x64.zip from scripts\build_winui_release.ps1.
$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $PSScriptRoot
Set-Location $RootDir

$ZipPath = Join-Path $RootDir "dist\DevEco2API-WinUI3-Windows-x64.zip"
if (-not (Test-Path $ZipPath)) {
    throw "Missing $ZipPath. Run scripts\build_winui_release.ps1 first."
}
$LauncherProject = Join-Path $RootDir "winui\DevEco2API.Launcher\DevEco2API.Launcher.csproj"
if (-not (Test-Path $LauncherProject)) {
    throw "Missing launcher project: $LauncherProject"
}

$Payload = Join-Path $RootDir "winui\DevEco2API.Launcher\payload.zip"
Copy-Item -Force $ZipPath $Payload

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
