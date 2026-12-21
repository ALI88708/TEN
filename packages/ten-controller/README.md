# TEN Controller 9.0.0 (TEN V9 Final)

Provider-independent desktop Controller for remote temporary environments and
QEMU guests. Tk provides the application UI; a separate pywebview/WebView2 child
process provides the native Windows Window VNC window.

## Requirements and installation

- Windows 10 Pro for the native viewer; Python 3.11+; Tk 8.6; Edge WebView2.
- `ten-core` is required. `pywebview` is installed only on Windows.

From the source checkout:

```powershell
python -m pip install --no-cache-dir -e .\packages\ten-core -e .\packages\ten-controller
python -m tek_controller
# or: ten-controller / tek-controller when the Scripts directory is on PATH
```

Useful commands:

```powershell
python -m tek_controller --version
python -m tek_controller --view connection
python -m tek_controller --settings path\to\controller.json
python -m tek_controller --smoke
python -m pytest
```

## Implemented surfaces

- Descriptor validation, provider capability display, local preferences, and
  explicit Idle/Preparing/Connecting/Running/Disconnected/Recovering/Stopping/
  Stopped/Failed/Expired states.
- Native Window VNC with automatic kickoff/cookie authentication and no manual
  VNC password prompt. Viewer close does not stop the VM.
- Authenticated WSS terminal to the provider's Bubblewrap-isolated Linux
  workspace (not the Windows guest or SSH), plus host metrics, runtime status,
  reset, shutdown, and stopped-VM export operations.
- Notebook snippet generation for manual-notebook providers, including the
  ordered guest profiles and Windows 11 TPM/Secure Boot requirements.

See the repository `README.md`, `docs/e2e-verification.md`, and
`docs/limitations.md` for verification boundaries.
