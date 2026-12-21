from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
NOTEBOOK = ROOT / "notebook" / "ten_runtime.ipynb"


def _cell(index: int) -> str:
    notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
    return "".join(notebook["cells"][index]["source"])


def test_alpine_checksum_mismatch_stops_the_notebook(tmp_path, monkeypatch):
    iso = tmp_path / "alpine.iso"
    payload = b"corrupt-iso-payload"
    iso.write_bytes(payload)
    monkeypatch.setattr("tek_runtime.fetch_iso.get_alpine", lambda: str(iso))

    class WrongChecksum:
        def read(self):
            return (hashlib.sha256(b"different-iso").hexdigest() + "  alpine.iso\n").encode()

    monkeypatch.setattr(
        "tek_runtime.iso_manager.urllib.request.urlopen",
        lambda *args, **kwargs: WrongChecksum(),
    )
    # The notebook imports urllib.request directly, so patch that shared module.
    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", lambda *args, **kwargs: WrongChecksum())

    with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
        exec(_cell(5), {})


def test_notebook_forces_ipv4_for_cloudflared_edge_before_starting_the_session():
    source = _cell(7)
    setting = "os.environ['TUNNEL_EDGE_IP_VERSION'] = '4'"
    assert setting in source
    assert source.index(setting) < source.index("main(")


def test_notebook_has_a_host_autotune_cell_before_the_start_cell():
    source = _cell(6)
    assert "autotune(preset=" in source
    assert "detect_gpus()" in source
    assert "container-only" in source
    # The report must explain the host-only GPU case instead of promising passthrough.
    assert "HOST-ONLY" in source


def test_notebook_start_cell_defaults_to_controller_driven_provisioning():
    source = _cell(7)
    assert "main(await_guest=True)" in source
    # Fixed-ISO boots stay available as explicit alternatives.
    assert "GuestConfig.from_local" in source
    assert "restrict=on" in source


def test_embedded_runtime_wheels_match_the_release_wheelhouse():
    source = _cell(3)
    for kind, filename in (
        ("core", "ten_core-9.1.0-py3-none-any.whl"),
        ("runtime", "ten_runtime-9.1.0-py3-none-any.whl"),
    ):
        match = re.search(rf"^{kind}_b64 = '([^']+)'$", source, re.MULTILINE)
        assert match, f"missing embedded {kind} wheel"
        embedded = base64.b64decode(match.group(1), validate=True)
        release = (ROOT / "dist" / filename).read_bytes()
        assert embedded == release, f"embedded {kind} wheel is stale"
        with zipfile.ZipFile(io.BytesIO(embedded)) as wheel:
            names = wheel.namelist()
            assert not any("__pycache__" in name or name.endswith(".pyc") for name in names)
            metadata_name = next(name for name in names if name.endswith(".dist-info/METADATA"))
            metadata = wheel.read(metadata_name).decode("utf-8")
        assert "Version: 9.1.0" in metadata
