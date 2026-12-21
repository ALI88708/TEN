# TEN Controller per-user installer for Windows 10/11 x64 (ARM64 unverified).
param(
  [string]$InstallDir = "$env:LOCALAPPDATA\TEN",
  [string]$WheelsDir = "$PSScriptRoot\packages"
)
$ErrorActionPreference = "Stop"
$python = Get-Command python -ErrorAction Stop
$venv = Join-Path $InstallDir "venv"
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
if (-not (Test-Path $venv)) { & $python.Source -m venv $venv }
$venvPython = Join-Path $venv "Scripts\python.exe"
$wheels = Get-ChildItem (Join-Path $WheelsDir "*.whl") -ErrorAction Stop
if (-not $wheels) { throw "No TEN wheels found in $WheelsDir" }
& $venvPython -m pip install --disable-pip-version-check --force-reinstall $wheels.FullName
& $venvPython -c "import tek_controller, webview; print('Controller and pywebview imports verified')"
$launcher = Join-Path $InstallDir "ten-controller.cmd"
Set-Content -Path $launcher -Encoding ASCII -Value "@echo off`r`n`"$venvPython`" -m tek_controller %*"
Write-Host "Installed. Run: $launcher"
Write-Host "WebView2 is still required for the native guest display."
Write-Host "No administrator privileges were requested. Windows ARM64 is unverified."
