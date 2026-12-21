"""Build TEN wheels and reproducible per-platform installation bundles."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    subprocess.run([sys.executable, str(ROOT / "tools" / "build_release.py")], check=True)
    output = ROOT / "dist" / "platform"
    wheels = sorted((ROOT / "dist").glob("*.whl"))
    if not wheels:
        raise RuntimeError("No wheels were built")
    for name in ("windows", "linux", "macos"):
        target = output / name
        packages = target / "packages"
        packages.mkdir(parents=True, exist_ok=True)
        for wheel in wheels:
            shutil.copy2(wheel, packages / wheel.name)
        for source in (ROOT / "packaging" / name).iterdir():
            if source.is_file():
                shutil.copy2(source, target / source.name)
        print(f"bundle: {target}")


if __name__ == "__main__":
    main()
