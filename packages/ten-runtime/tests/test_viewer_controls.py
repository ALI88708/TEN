"""Execute the real viewer JavaScript against a small DOM/noVNC harness."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tek_runtime.crypto import generate_secret
from tek_runtime.viewer import render_viewer_page

NODE = shutil.which("node")
HARNESS = Path(__file__).with_name("viewer_dom_harness.js")
pytestmark = pytest.mark.skipif(NODE is None, reason="Node.js is required for viewer JS control tests")


def _scripts() -> str:
    html, _ = render_viewer_page(generate_secret(), "viewer.example")
    scripts = re.findall(r"<script[^>]*>(.*?)</script>", html, flags=re.DOTALL)
    assert len(scripts) == 2
    return "\n".join(scripts)


@pytest.mark.parametrize("mode", ["module-failure", "success", "fullscreen-rejection", "cad-error"])
def test_viewer_controls(mode):
    env = dict(os.environ)
    env["TEN_VIEWER_SCRIPTS"] = _scripts()
    result = subprocess.run(
        [NODE, str(HARNESS), mode],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.startswith("PASS"), result.stdout + result.stderr
