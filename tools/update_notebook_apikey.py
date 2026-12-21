"""Update the notebook's credential cell and add an API key status cell."""
from __future__ import annotations

import io
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOTEBOOK = ROOT / "notebook" / "ten_runtime.ipynb"

CREDENTIAL_CELL = '''# ── PRIVATE: credentials ─────────────────────────────────────────────
# HOW TO USE:
#   1) Replace the xxxxx below with your secret (Controller:
#      Connection -> Generate Secret -> Copy), then run this cell.
#   2) Re-run the start cell so the runtime picks it up.
#   3) Put the SAME value in the Controller: Connection -> Paste Key.
# If you leave the placeholder unchanged, the OUTPUT asks you to set it.
# WARNING: clear YOUR_SECRET before saving or sharing this notebook.
import os

YOUR_SECRET = "xxxxxxxxxxxxxxxxxxxxxxxx"   # <<< replace the x's with your secret

_PLACEHOLDER = "xxxxxxxxxxxxxxxxxxxxxxxx"
if YOUR_SECRET == _PLACEHOLDER or not YOUR_SECRET.strip():
    _state = "still contains the placeholder (xxx...)" if YOUR_SECRET == _PLACEHOLDER else "is empty"
    print('[SECRET] ============== ACTION NEEDED ==============')
    print(f'[SECRET] YOUR_SECRET {_state}.')
    print('[SECRET] Paste your secret over the xxxxx above, then re-run')
    print('[SECRET] this cell so the runtime can authenticate.')
    print('[SECRET] To CHANGE it later: edit the value and re-run this')
    print('[SECRET] cell, then re-run the start cell.')
    print('[SECRET] (Or clear it to an empty string and continue with the')
    print('[SECRET]  managed API key that the start cell prints once.)')
    print('[SECRET] ============================================')
    del _state
else:
    os.environ['TEN_SESSION_SECRET'] = YOUR_SECRET
    os.environ['TEK_SESSION_SECRET'] = YOUR_SECRET   # legacy name, same value
    print('[SECRET] YOUR_SECRET is set - the runtime will authenticate with it.')
    print('[SECRET] Managed API key is disabled while an external secret is set.')
    print('[SECRET] Put the SAME value in the Controller: Connection -> Paste Key,')
    print('[SECRET] then Fetch & Connect (the pair code must match).')
    print('[SECRET] To CHANGE it later: edit YOUR_SECRET above, re-run this cell,')
    print('[SECRET] then re-run the start cell.')
'''

APIKEY_CELL = '''# ── API key status (never prints the key) ────────────────────────────
# Shows runtime id, version, expiry and storage capabilities only.
# The key itself is revealed exactly once, when it is first created.
import json
import os
from pathlib import Path

_state_dir = Path(os.environ.get('TEN_STATE_DIR', str(Path.home() / '.ten')))
_env_file = _state_dir / '.env'
if _env_file.exists():
    for _line in _env_file.read_text(encoding='utf-8').splitlines():
        if _line.startswith(('TEN_RUNTIME_ID=', 'TEN_API_KEY_META=')):
            print('[API KEY]', _line)
    print('[API KEY] Storage:', _env_file, '(keep it private, chmod 600)')
    print('[API KEY] The key is not printed again. Rotate it from the Controller')
    print('[API KEY] with Generate API Key, or let the 7-day auto-renewal run.')
else:
    print('[API KEY] No managed .env state was found.')
    print('[API KEY] Either an external secret is in use, or this provider has no')
    print('[API KEY] persistent storage: save the key in the Controller now.')
'''




def main() -> None:
    notebook = json.loads(io.open(NOTEBOOK, encoding="utf-8").read())
    cells = notebook["cells"]

    assert "PRIVATE: credentials" in "".join(cells[2]["source"])
    cells[2]["source"] = CREDENTIAL_CELL.splitlines(keepends=True)

    status = {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": APIKEY_CELL.splitlines(keepends=True),
    }
    if not any("API key status" in "".join(c["source"]) for c in cells):
        cells.append(status)

    io.open(NOTEBOOK, "w", encoding="utf-8", newline="\n").write(
        json.dumps(notebook, indent=1, ensure_ascii=False) + "\n"
    )
    print("notebook credential cell, instructions and API key status cell updated")


if __name__ == "__main__":
    main()
