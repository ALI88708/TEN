"""Add SENTRY capability reporting to the notebook autotune cell."""
from __future__ import annotations

import io
import json
from pathlib import Path

path = Path(__file__).resolve().parent.parent / "notebook" / "ten_runtime.ipynb"
notebook = json.loads(io.open(path, encoding="utf-8").read())
source = "".join(notebook["cells"][6]["source"])
addition = '''
from tek_runtime.sentry import detect_capabilities as _detect_sentry
_sentry = _detect_sentry()
print(f"SENTRY capability: {_sentry.mode}")
if _sentry.missing:
    print("  isolated fallback (restrict=on): " + ", ".join(_sentry.missing))
else:
    print("  Secure Internet uses per-VM TAP + nftables + NAT + gateway DNS.")
'''
if "SENTRY capability:" not in source:
    notebook["cells"][6]["source"] = (source + addition).splitlines(keepends=True)
io.open(path, "w", encoding="utf-8", newline="\n").write(
    json.dumps(notebook, indent=1, ensure_ascii=False) + "\n"
)
print("SENTRY capability reporting added to notebook")
