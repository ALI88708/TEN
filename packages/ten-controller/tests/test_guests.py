"""Guest catalog: validation, persistence, and provisioning payloads."""
from __future__ import annotations

import json

import pytest

from tek_controller.guests import (
    GuestEntry,
    GuestEntryError,
    alpine_entry,
    delete_custom,
    load_catalog,
    load_custom,
    save_custom,
    upsert_custom,
)


def test_alpine_is_always_first_and_builtin():
    catalog = load_catalog()
    assert catalog[0].alpine is True
    assert catalog[0].to_payload()["alpine"] is True
    assert "iso_url" not in catalog[0].to_payload()


def test_payload_is_secure_sentry_network_and_whitelisted():
    entry = GuestEntry(name="Debian", iso_url="https://example.com/d.iso", disk_gb=20)
    payload = entry.to_payload()
    assert payload["network"] == "sentry"
    assert payload["iso_url"] == "https://example.com/d.iso"
    assert "extra_qemu_args" not in payload
    assert "pci_id" not in payload
    assert "ram_mb" not in payload and "vcpu" not in payload


def test_optional_resources_are_included_when_set():
    entry = GuestEntry(
        name="Windows 11", iso_url="https://example.com/w.iso",
        ram_mb=8192, vcpu=4, firmware="uefi", machine="q35",
        tpm=True, secure_boot=True, gpu="passthrough-compute",
    )
    payload = entry.to_payload()
    assert payload["ram_mb"] == 8192 and payload["vcpu"] == 4
    assert payload["tpm"] and payload["secure_boot"]
    assert payload["gpu"] == "passthrough-compute"


@pytest.mark.parametrize("entry", [
    GuestEntry(name=""),
    GuestEntry(name="x" * 100),
    GuestEntry(name="bad", iso_url="ftp://example.com/a.iso"),
    GuestEntry(name="bad", iso_url="https://user:pw@example.com/a.iso"),
    GuestEntry(name="bad", iso_url="http://example.com/a.iso"),
    GuestEntry(name="bad", iso_url="https://e.com/a.iso", sha256="zz"),
    GuestEntry(name="bad", iso_url="https://e.com/a.iso", disk_gb=-1),
    GuestEntry(name="bad", iso_url="https://e.com/a.iso", ram_mb=1),
    GuestEntry(name="bad", iso_url="https://e.com/a.iso", vcpu=0),
    GuestEntry(name="bad", iso_url="https://e.com/a.iso", firmware="bios2"),
    GuestEntry(name="bad", iso_url="https://e.com/a.iso", machine="q36"),
    GuestEntry(name="bad", iso_url="https://e.com/a.iso", gpu="quantum"),
    GuestEntry(name="bad", iso_url="https://e.com/a.iso", tuning="ludicrous"),
    GuestEntry(name="bad", iso_url="https://e.com/a.iso", secure_boot=True),
    GuestEntry(name="bad", iso_url="https://e.com/a.iso", alpine=True),
])
def test_invalid_entries_rejected(entry):
    with pytest.raises(GuestEntryError):
        entry.validate()


def test_http_with_checksum_is_allowed():
    entry = GuestEntry(name="ok", iso_url="http://example.com/a.iso", sha256="a" * 64)
    assert entry.to_payload()["sha256"] == "a" * 64


def test_save_load_roundtrip(tmp_path):
    path = tmp_path / "guests.json"
    entries = [
        GuestEntry(name="Debian", iso_url="https://example.com/d.iso", disk_gb=20),
        GuestEntry(name="Windows 11", iso_url="https://example.com/w.iso",
                   firmware="uefi", machine="q35", secure_boot=True, tpm=True),
    ]
    save_custom(entries, path)
    loaded = load_custom(path)
    assert [e.name for e in loaded] == ["Debian", "Windows 11"]
    assert loaded[1].secure_boot is True
    assert loaded[0].disk_gb == 20
    # File contains no secrets and is valid JSON.
    raw = json.loads(path.read_text())
    assert raw["schema"] == "ten.guests.v1"


def test_corrupt_file_yields_empty_custom_list(tmp_path):
    path = tmp_path / "guests.json"
    path.write_text("{not json")
    assert load_custom(path) == []
    path.write_text('{"guests": [{"name": "ok", "iso_url": "https://e.com/a.iso"}, {"bad": 1}]}')
    assert [e.name for e in load_custom(path)] == ["ok"]


def test_missing_file_is_not_an_error(tmp_path):
    assert load_custom(tmp_path / "nope.json") == []


def test_upsert_replaces_by_name_and_delete_removes(tmp_path):
    path = tmp_path / "guests.json"
    upsert_custom(GuestEntry(name="Debian", iso_url="https://e.com/old.iso"), path)
    upsert_custom(GuestEntry(name="Debian", iso_url="https://e.com/new.iso"), path)
    upsert_custom(GuestEntry(name="Alpine custom", iso_url="https://e.com/a.iso"), path)
    entries = load_custom(path)
    assert len(entries) == 2
    assert [e for e in entries if e.name == "Debian"][0].iso_url == "https://e.com/new.iso"
    delete_custom("Debian", path)
    assert [e.name for e in load_custom(path)] == ["Alpine custom"]


def test_alpine_entry_payload_matches_runtime_validation():
    from tek_runtime.provision import guest_config_from_payload

    guest = guest_config_from_payload(alpine_entry().to_payload())
    assert guest.iso.url == "alpine"
    assert guest.network == "sentry"


def test_custom_entry_payload_is_accepted_by_the_runtime():
    from tek_runtime.provision import guest_config_from_payload

    entry = GuestEntry(
        name="Windows 11", iso_url="https://example.com/w.iso",
        disk_gb=64, ram_mb=8192, vcpu=4, firmware="uefi", machine="q35",
        gpu="passthrough-compute", tuning="performance", tpm=True, secure_boot=True,
    )
    guest = guest_config_from_payload(entry.to_payload())
    assert guest.machine == "q35"
    assert guest.gpu == "passthrough-compute"
    assert guest.tuning == "performance"
