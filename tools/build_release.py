"""Build TEN wheels and re-embed them in the release notebook.

Usage:
    python tools/build_release.py [--zip]

Steps:
  1. Build ten-core / ten-runtime / ten-controller wheels into dist/.
  2. Update the notebook's embedded base64 wheels and version references.
  3. Optionally pack a release ZIP (wheels + notebook + README/CHANGELOG).

The notebook test suite (tests/test_notebook_release.py) verifies that the
embedded wheels are byte-identical to dist/ and carry the expected version.
"""
from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
NOTEBOOK = ROOT / "notebook" / "ten_runtime.ipynb"
VERSION = "9.1.0"


def build_wheels() -> None:
    DIST.mkdir(exist_ok=True)
    for stale in DIST.glob("ten_*-*.whl"):
        stale.unlink()
    subprocess.run(
        [
            sys.executable, "-m", "pip", "wheel",
            "--no-deps", "--no-build-isolation", "--no-cache-dir",
            "-w", str(DIST),
            str(ROOT / "packages" / "ten-core"),
            str(ROOT / "packages" / "ten-runtime"),
            str(ROOT / "packages" / "ten-controller"),
        ],
        check=True,
    )


def embed_notebook_wheels() -> None:
    notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
    cell = "".join(notebook["cells"][3]["source"])
    # Versioned filenames/assertions first; base64 never contains '.', so the
    # payload cannot be corrupted by this replacement order.
    cell = re.sub(r"9\.0\.0", VERSION, cell)
    for kind, dist_name in (("core", "ten_core"), ("runtime", "ten_runtime")):
        wheel = DIST / f"{dist_name}-{VERSION}-py3-none-any.whl"
        encoded = base64.b64encode(wheel.read_bytes()).decode()
        cell, count = re.subn(
            rf"^{kind}_b64 = '[^']*'$",
            f"{kind}_b64 = '{encoded}'",
            cell,
            flags=re.MULTILINE,
        )
        if count != 1:
            raise RuntimeError(f"could not find the embedded {kind} wheel in cell 3")
    notebook["cells"][3]["source"] = cell.splitlines(keepends=True)
    NOTEBOOK.write_text(
        json.dumps(notebook, indent=1, ensure_ascii=False) + "\n", encoding="utf-8",
    )


def pack_zip() -> Path:
    target = DIST / f"TEN-{VERSION}-release.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for wheel in sorted(DIST.glob("ten_*-*.whl")):
            archive.write(wheel, f"dist/{wheel.name}")
        archive.write(NOTEBOOK, "notebook/ten_runtime.ipynb")
        for doc in ("README.md", "CHANGELOG.md", "LICENSE"):
            archive.write(ROOT / doc, doc)
        for doc in ("protocol.md", "limitations.md"):
            archive.write(ROOT / "docs" / doc, f"docs/{doc}")
    return target


def main() -> None:
    build_wheels()
    embed_notebook_wheels()
    for wheel in sorted(DIST.glob("ten_*-*.whl")):
        print(f"built {wheel.name} ({wheel.stat().st_size:,} bytes)")
    print("notebook: embedded wheels and version references updated")
    if "--zip" in sys.argv:
        print(f"release archive: {pack_zip()}")


if __name__ == "__main__":
    main()
