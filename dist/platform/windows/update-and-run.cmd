@echo off
setlocal
rem Create/reuse an isolated bundle venv, force-install the bundled TEN wheels,
rem verify the imported module contains Paste Key, then launch that exact venv.
rem Optional first argument: a custom venv Python executable.
set "WHEELS=%~dp0packages"
set "TEN_PY=%~dp0.venv\Scripts\python.exe"
if not "%~1"=="" set "TEN_PY=%~1"
if not exist "%TEN_PY%" (
  if not "%~1"=="" (
    echo ERROR: Custom Python not found: "%TEN_PY%"
    exit /b 2
  )
  where python >nul 2>&1
  if errorlevel 1 (
    echo ERROR: Python 3.11+ was not found on PATH.
    exit /b 2
  )
  python -m venv --system-site-packages "%~dp0.venv"
  if errorlevel 1 exit /b 2
)
"%TEN_PY%" -m pip install --disable-pip-version-check --force-reinstall "%WHEELS%\ten_core-9.1.0-py3-none-any.whl" "%WHEELS%\ten_controller-9.1.0-py3-none-any.whl"
if errorlevel 1 exit /b 3
"%TEN_PY%" -c "import inspect, tek_controller; from tek_controller.views.connection import ConnectionView; s=inspect.getsource(ConnectionView._build_input); print('Active module:', tek_controller.__file__); print('Paste Key control:', 'Paste Key' in s); raise SystemExit(0 if 'Paste Key' in s else 4)"
if errorlevel 1 (
  echo ERROR: Updated Controller code is not active; refusing to launch a stale UI.
  exit /b 4
)
"%TEN_PY%" -m tek_controller
exit /b %ERRORLEVEL%
