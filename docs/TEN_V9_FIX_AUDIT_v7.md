# TEN V9 requested-fix audit — V7

## Result

- Inspected `TEN-V9-Final-fixed-v6.zip` directly; the requested features and
  regression fixes were present in the source, the Windows wheel, and installer
  artifacts. The V6 artifact audit passed **15/15 checks**. No prior feature was
  found removed or disabled.
- V7 makes the Paste Key widget explicitly enabled, adds a reproducible release
  audit, and changes the Windows launcher so it uses a bundle-local Python
  environment instead of depending on a previously installed shortcut or
  environment. It reports the exact imported module path and refuses to launch
  if the active module does not contain Paste Key.
- The notebook credential cell is checked for the x-placeholder, never for or
  printed with any live credential. Its default remains the placeholder and the
  ACTION NEEDED branch is present.

## Requested updates and artifact evidence

| Request/fix | Evidence in V7 |
|---|---|
| Notebook credential variable with placeholder and action-needed output | `notebook/ten_runtime.ipynb`, credentials code cell |
| Managed API key default and external-secret legacy mode | Notebook introduction; `tek_runtime/apikey.py` |
| Paste API key in Controller | `ConnectionView` creates `Paste Key`, routes clipboard parsing, supports Ctrl+V, and explicitly sets `state="normal"` |
| ISO/guest picker reopens after closing | `_needs_provision_prompt`, `_provision_dialog_alive`; `test_provision_prompt_reopen.py` |
| Windows packaged UI uses the fixed code | Controller wheel in each platform package is synchronized with `dist/ten_controller...whl` |
| Existing same-version installs are refreshed | Windows/Linux/macOS installers use `--force-reinstall` |
| Windows starts the exact bundled environment | `dist/platform/windows/update-and-run.cmd`: bundle-local `.venv`, forced wheel install, imported-file print, Paste Key preflight, then launch |
| Provider-neutral docs and required disclaimer | Notebook/README and `LICENSE` disclaimer section |

## Verification (actual sandbox test results)

- Full Core: **36 passed, 3 skipped**.
- Full Controller: **281 passed, 79 skipped**.
- Full Runtime: **578 passed, 28 skipped**.
- Full Mesh: **43 passed, 0 skipped**.
- Dedicated Paste Key + ISO picker + packaging tests: **27 passed**.
- `python tools/audit_release_fixes.py`: **23/23 checks passed**.
- Aggregate full-suite result: **938 passed, 110 skipped, 0 failed**.

## Not Verified

- The Windows GUI was not run on a real Windows desktop in this sandbox. The
  user's screenshots show a UI without Paste Key, but do not identify which
  Python executable or application shortcut launched it. The V7 launcher is
  designed to remove that ambiguity; its Windows-side execution still requires
  confirmation by running it on the user's machine.
- DNS/tunnel reachability from the user's Windows/network is not proven by these
  package checks.
