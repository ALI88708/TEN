from __future__ import annotations

import socket

from tek_controller import app_dns


def test_quick_tunnel_lookup_uses_primary_then_secondary(monkeypatch):
    monkeypatch.setattr(app_dns, "_cache", {})
    calls = []

    def query(host, qtype, server):
        calls.append((qtype, server))
        if qtype == 1 and server == "1.0.0.1":
            return ["104.16.230.132"], 60
        if qtype == 28 and server == "1.1.1.1":
            return ["2606:4700::6810:e684"], 60
        return [], 0

    monkeypatch.setattr(app_dns, "_query_server", query)
    result = app_dns._resolve_tunnel("fresh.trycloudflare.com")

    assert result == (
        (socket.AF_INET, "104.16.230.132"),
        (socket.AF_INET6, "2606:4700::6810:e684"),
    )
    assert calls == [
        (1, "1.1.1.1"),
        (1, "1.0.0.1"),
        (28, "1.1.1.1"),
    ]


def test_app_resolver_converts_cloudflare_answer_to_addrinfo(monkeypatch):
    monkeypatch.setattr(
        app_dns, "_resolve_tunnel",
        lambda _host: ((socket.AF_INET, "104.16.230.132"),),
    )
    calls = []

    def system_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        calls.append((host, port, family, type, proto, flags))
        return [(family or socket.AF_INET, type, proto, "", (host, port))]

    result = app_dns._app_getaddrinfo(
        "fresh.trycloudflare.com", 443, socket.AF_INET,
        socket.SOCK_STREAM, 0, 0, system_getaddrinfo=system_getaddrinfo,
    )

    assert result[0][-1] == ("104.16.230.132", 443)
    assert calls[0][0] == "104.16.230.132"
    assert calls[0][-1] & socket.AI_NUMERICHOST


def test_non_tunnel_names_stay_on_system_resolver():
    calls = []

    def system_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        calls.append(host)
        return ["system-result"]

    result = app_dns._app_getaddrinfo(
        "example.com", 443, system_getaddrinfo=system_getaddrinfo,
    )
    assert result == ["system-result"]
    assert calls == ["example.com"]


def test_os_resolver_is_fallback_if_cloudflare_dns_fails(monkeypatch):
    monkeypatch.setattr(app_dns, "_resolve_tunnel", lambda _host: ())
    calls = []

    def system_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        calls.append(host)
        return ["fallback"]

    assert app_dns._app_getaddrinfo(
        "fresh.trycloudflare.com", 443, system_getaddrinfo=system_getaddrinfo,
    ) == ["fallback"]
    assert calls == ["fresh.trycloudflare.com"]


def test_install_is_process_local_and_idempotent(monkeypatch):
    original = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", original)
    app_dns.install()
    installed = socket.getaddrinfo
    assert installed is app_dns._app_getaddrinfo
    app_dns.install()
    assert socket.getaddrinfo is installed
