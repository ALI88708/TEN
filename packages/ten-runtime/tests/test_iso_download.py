"""ISO download path against a REAL local HTTP server (curl does the download)."""
import functools, hashlib, http.server, os, shutil, sys, threading
import pytest
sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent))
from tek_runtime.iso_manager import IsoError, IsoSpec, prepare, safe_url_for_log

pytestmark = pytest.mark.skipif(not shutil.which("curl"), reason="curl not installed")
DATA = (b"\x5a" * (3 * 1024 * 1024))


@pytest.fixture
def web(tmp_path):
    root = tmp_path / "www"; root.mkdir()
    (root / "ok.iso").write_bytes(DATA)
    (root / "tiny.iso").write_bytes(b"x" * 100)
    H = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    H.log_message = lambda *a, **k: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", tmp_path / "cache"
    srv.shutdown(); srv.server_close()


def test_url_credentials_never_appear_in_log_or_error_text():
    raw = "https://user:secret@example.com/os.iso?X-Amz-Signature=topsecret&x=1"
    safe = safe_url_for_log(raw)
    assert safe == "https://example.com/os.iso"
    assert "secret" not in safe and "topsecret" not in safe


def test_default_iso_display_name_never_contains_url_credentials_or_query():
    spec = IsoSpec.from_url(
        "https://user:secret@example.com/images/os.iso?token=topsecret"
    )
    assert spec.display_name == "os.iso"
    assert "secret" not in spec.display_name
    assert "topsecret" not in spec.display_name


def test_iso_source_is_exactly_one_of_path_or_url():
    with pytest.raises(ValueError, match="exactly one"):
        IsoSpec(path="/tmp/local.iso", url="https://example.com/other.iso")


def test_remote_http_iso_requires_a_sha256_digest():
    with pytest.raises(ValueError, match="HTTPS|SHA-256"):
        IsoSpec.from_url("http://example.com/os.iso")
    spec = IsoSpec.from_url("http://example.com/os.iso", sha256="ab" * 32)
    assert spec.url.startswith("http://")


def test_loopback_http_iso_remains_available_for_local_development():
    spec = IsoSpec.from_url("http://127.0.0.1:8000/os.iso")
    assert spec.url.startswith("http://")


def test_sha256_syntax_is_validated_before_download():
    with pytest.raises(ValueError, match="64 hexadecimal"):
        IsoSpec.from_url("https://example.com/os.iso", sha256="not-a-hash")


def test_download_and_verify_sha256(web):
    base, cache = web; cache.mkdir()
    sha = hashlib.sha256(DATA).hexdigest()
    path = prepare(IsoSpec.from_url(f"{base}/ok.iso", sha256=sha), cache_dir=str(cache))
    assert open(path, "rb").read() == DATA


def test_same_filename_from_different_urls_does_not_share_cache(web):
    base, cache = web; cache.mkdir()
    first = prepare(IsoSpec.from_url(f"{base}/ok.iso?version=one"), cache_dir=str(cache))
    second = prepare(IsoSpec.from_url(f"{base}/ok.iso?version=two"), cache_dir=str(cache))
    assert first != second


def test_successful_download_leaves_no_partial_file(web):
    base, cache = web; cache.mkdir()
    path = prepare(IsoSpec.from_url(f"{base}/ok.iso"), cache_dir=str(cache))
    assert os.path.exists(path)
    assert not (cache / (os.path.basename(path) + ".part")).exists()


def test_second_call_reuses_the_cached_download(web):
    base, cache = web; cache.mkdir()
    p1 = prepare(IsoSpec.from_url(f"{base}/ok.iso"), cache_dir=str(cache))
    mtime = os.path.getmtime(p1)
    p2 = prepare(IsoSpec.from_url(f"{base}/ok.iso"), cache_dir=str(cache))
    assert p1 == p2 and os.path.getmtime(p2) == mtime


def test_wrong_sha256_fails_and_removes_the_bad_download(web):
    base, cache = web; cache.mkdir()
    with pytest.raises(IsoError) as e:
        prepare(IsoSpec.from_url(f"{base}/ok.iso", sha256="0" * 64), cache_dir=str(cache))
    assert e.value.code == "SHA256_MISMATCH"
    assert not (cache / "ok.iso").exists(), "a corrupt download must not stay in the cache"


def test_404_is_a_clear_error(web):
    base, cache = web; cache.mkdir()
    with pytest.raises(IsoError) as e:
        prepare(IsoSpec.from_url(f"{base}/missing.iso"), cache_dir=str(cache))
    assert e.value.code == "ISO_DOWNLOAD_FAILED"


def test_too_small_download_is_rejected_and_removed(web):
    base, cache = web; cache.mkdir()
    with pytest.raises(IsoError) as e:
        prepare(IsoSpec.from_url(f"{base}/tiny.iso"), cache_dir=str(cache))
    assert e.value.code == "ISO_TOO_SMALL" and not (cache / "tiny.iso").exists()


def test_local_user_file_is_never_deleted_on_sha_mismatch(tmp_path):
    f = tmp_path / "mine.iso"; f.write_bytes(DATA)
    with pytest.raises(IsoError):
        prepare(IsoSpec.from_path(str(f), sha256="1" * 64))
    assert f.exists(), "TEK must not delete a file the user supplied"


def test_redirects_cannot_downgrade_an_iso_download_to_http(tmp_path, monkeypatch):
    captured = []

    def fake_run(cmd, **kwargs):
        captured.extend(cmd)
        class Result:
            returncode = 1
        return Result()

    monkeypatch.setattr("tek_runtime.iso_manager.subprocess.run", fake_run)
    with pytest.raises(IsoError):
        prepare(IsoSpec.from_url("https://example.com/image.iso"), cache_dir=str(tmp_path))
    redirect_protocols = captured[captured.index("--proto-redir") + 1]
    assert redirect_protocols == "=https"


def test_download_failure_removes_partial_file(tmp_path, monkeypatch):
    """REGRESSION (V9 audit): a failed transfer must not poison the cache.

    The cache check only looks at existence + size, so a partial file
    left by a failed curl would be reused as a 'cached' ISO forever.
    """
    from tek_runtime.iso_manager import IsoError, IsoSpec, prepare

    def fake_run(cmd, **kwargs):
        class Result:
            returncode = 1
        dest = cmd[cmd.index("-o") + 1]
        with open(dest, "wb") as f:
            f.write(b"x" * (2 * 1024 * 1024))   # >1 MB partial file
        return Result()

    monkeypatch.setattr("tek_runtime.iso_manager.subprocess.run", fake_run)
    spec = IsoSpec.from_url("https://example.com/image.iso")
    with pytest.raises(IsoError) as exc:
        prepare(spec, cache_dir=str(tmp_path))
    assert exc.value.code == "ISO_DOWNLOAD_FAILED"
    assert not (tmp_path / "image.iso").exists(), "partial download must be removed"


def test_too_small_error_does_not_leak_url_query(tmp_path, monkeypatch):
    """REGRESSION (V9 audit): error text must use the sanitized URL —
    signed query strings/userinfo must never reach logs or the UI."""
    from tek_runtime.iso_manager import IsoError, IsoSpec, prepare

    def fake_run(cmd, **kwargs):
        class Result:
            returncode = 0
        dest = cmd[cmd.index("-o") + 1]
        with open(dest, "wb") as f:
            f.write(b"tiny")
        return Result()

    monkeypatch.setattr("tek_runtime.iso_manager.subprocess.run", fake_run)
    secret = "SUPERSECRET TOKEN VALUE"
    spec = IsoSpec.from_url(f"https://example.com/tiny.iso?token={secret.replace(' ', '%20')}")
    with pytest.raises(IsoError) as exc:
        prepare(spec, cache_dir=str(tmp_path))
    assert exc.value.code == "ISO_TOO_SMALL"
    assert secret.replace("%20", " ").split()[0] not in str(exc.value)
    assert "token=" not in str(exc.value)
    assert not (tmp_path / "tiny.iso").exists()


def test_alpine_download_failure_removes_partial_file(tmp_path, monkeypatch):
    """REGRESSION (V9 audit): same cache-poisoning fix for the alpine path."""
    from tek_runtime import fetch_iso

    class FakeResp:
        def read(self):
            return b'<a href="alpine-virt-3.22.0-x86_64.iso">x</a>'

    monkeypatch.setattr(
        fetch_iso.urllib.request, "urlopen",
        lambda *a, **k: FakeResp(),
    )

    def fake_run(cmd, **kwargs):
        class Result:
            returncode = 1
        dest = cmd[cmd.index("-o") + 1]
        with open(dest, "wb") as f:
            f.write(b"y" * (11 * 1024 * 1024))   # > 10 MB partial
        return Result()

    monkeypatch.setattr(fetch_iso.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="download failed"):
        fetch_iso.get_alpine(cache_dir=str(tmp_path))
    assert not (tmp_path / "alpine-virt.iso").exists()
