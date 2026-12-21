"""A cloudflared log URL is not ready until its hostname resolves."""
from __future__ import annotations

import pytest

from tek_runtime import tunnel


HOST_URL = "https://fresh-tunnel.trycloudflare.com"


def test_dns_resolves_tunnel_hostname(monkeypatch):
    calls = []
    monkeypatch.setattr(tunnel, "_dns_resolves", lambda url: calls.append(url) or True)
    assert tunnel._wait_for_dns(HOST_URL, timeout_s=0) is True
    assert calls == [HOST_URL]


def test_dns_wait_retries_brief_propagation(monkeypatch):
    outcomes = iter([False, True])
    monkeypatch.setattr(tunnel, "_dns_resolves", lambda _url: next(outcomes))
    monkeypatch.setattr(tunnel.time, "sleep", lambda _seconds: None)
    assert tunnel._wait_for_dns(HOST_URL, timeout_s=2) is True


def test_dns_wait_rejects_hostname_that_never_resolves(monkeypatch):
    monkeypatch.setattr(tunnel, "_dns_resolves", lambda _url: False)
    monkeypatch.setattr(tunnel.time, "monotonic", lambda: 10.0)
    assert tunnel._wait_for_dns(HOST_URL, timeout_s=0) is False


def test_url_is_not_returned_when_dns_is_unavailable(monkeypatch):
    class Running:
        def poll(self):
            return None

    monkeypatch.setattr(tunnel, "_proc", Running())
    monkeypatch.setattr(tunnel, "_try_parse_log", lambda: HOST_URL)
    monkeypatch.setattr(tunnel, "_wait_for_dns", lambda *_a, **_k: False)
    assert tunnel._wait_for_tunnel_url(timeout=1) is None


def test_url_is_returned_only_after_dns_resolves(monkeypatch):
    class Running:
        def poll(self):
            return None

    monkeypatch.setattr(tunnel, "_proc", Running())
    monkeypatch.setattr(tunnel, "_try_parse_log", lambda: HOST_URL)
    monkeypatch.setattr(tunnel, "_wait_for_dns", lambda *_a, **_k: True)
    assert tunnel._wait_for_tunnel_url(timeout=1) == HOST_URL


def test_start_retries_http2_then_fails_with_dns_specific_error(monkeypatch):
    launches = []
    stops = []
    outcomes = iter([None, None])
    monkeypatch.setattr(tunnel, "_proc", None)
    monkeypatch.setattr(tunnel, "_launch", lambda args=None: launches.append(args))
    monkeypatch.setattr(tunnel, "_wait_for_tunnel_url", lambda _timeout: next(outcomes))
    monkeypatch.setattr(tunnel, "stop", lambda: stops.append(True))

    with pytest.raises(RuntimeError, match="DNS-resolvable tunnel URL"):
        tunnel.start(timeout=1)

    assert launches == [None, ["--protocol", "http2"]]
    assert len(stops) == 2
