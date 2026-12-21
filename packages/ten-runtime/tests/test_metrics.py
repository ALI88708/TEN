"""Unit tests for metrics.py.

metrics.py reads /proc and /sys, so it only runs on Linux (the Kaggle host).
On other platforms every test here is skipped instead of failing on a missing
/proc/stat.
"""
import sys

import pytest

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent.parent.parent))
from tek_runtime.metrics import cpu_count, ram_info, disk_info, gpu_info, snapshot

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="metrics.py reads /proc (Linux only)"
)


def test_cpu_count_positive():     assert cpu_count() >= 1
def test_ram_total_positive():     assert ram_info()["total_mb"] > 0
def test_ram_percent_range():      r = ram_info(); assert 0 <= r["percent"] <= 100
def test_disk_fallback():          d = disk_info("/nonexistent"); assert d["path"] == "/tmp"
def test_disk_free_positive():     assert disk_info("/tmp")["free_gb"] > 0
def test_gpu_none_or_dict():       r = gpu_info(); assert r is None or isinstance(r, dict)


def test_snapshot_keys():
    s = snapshot()
    for k in ("timestamp", "cpu", "ram", "disk", "qemu", "procs"):
        assert k in s


def test_snapshot_no_secrets():
    dump = str(snapshot()).lower()
    for w in ("password", "token", "secret"):
        assert w not in dump


def test_cpu_percent_range():
    from tek_runtime.metrics import cpu_percent
    r = cpu_percent()
    assert r is None or 0 <= r <= 100


def test_cpu_percent_clamped_on_impossible_idle_drop(monkeypatch):
    """REGRESSION (V9 audit): a raced sample must never report <0% CPU."""
    from tek_runtime import metrics
    # cur: idle=9, total=12  vs prev: idle=0, total=10
    #   -> idle_d=9 > tot_d=2 -> raw = -350% without the clamp.
    monkeypatch.setattr(
        metrics, "_read", lambda p, d="": "cpu 3 0 0 9 0 0 0 0 0 0\n"
    )
    monkeypatch.setattr(metrics, "_prev_cpu", (0.0, 10.0))
    r = metrics.cpu_percent()
    assert r is not None and 0 <= r <= 100, f"clamped value out of range: {r}"


def test_cpu_percent_clamped_above_100(monkeypatch):
    """REGRESSION (V9 audit): a raced sample must never report >100% CPU."""
    from tek_runtime import metrics
    # cur: idle=3, total=15 vs prev: idle=9, total=12
    #   -> idle_d=-6 -> raw = 300% without the clamp.
    monkeypatch.setattr(
        metrics, "_read", lambda p, d="": "cpu 12 0 0 3 0 0 0 0 0 0\n"
    )
    monkeypatch.setattr(metrics, "_prev_cpu", (9.0, 12.0))
    r = metrics.cpu_percent()
    assert r is not None and 0 <= r <= 100, f"clamped value out of range: {r}"
