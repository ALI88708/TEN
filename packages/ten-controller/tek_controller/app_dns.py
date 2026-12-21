"""Process-local DNS preference for Cloudflare Quick Tunnel hosts.

This module does not change Windows or system-wide DNS settings. It only
intercepts Python name lookups for ``*.trycloudflare.com`` in this Controller
process, querying Cloudflare's public DNS servers directly in this order:
1.1.1.1, then 1.0.0.1. Other names continue through the operating-system
resolver. If both Cloudflare resolvers fail, the OS resolver is a last-resort
fallback so a restrictive network does not make the application less usable.
"""
from __future__ import annotations

import ipaddress
import secrets
import socket
import struct
import threading
import time
from typing import Callable

DNS_SERVERS = ("1.1.1.1", "1.0.0.1")
_TUNNEL_SUFFIX = ".trycloudflare.com"
_DNS_TIMEOUT_S = 0.8
_CACHE_MAX_S = 120

_SYSTEM_GETADDRINFO = socket.getaddrinfo
_cache: dict[str, tuple[float, tuple[tuple[int, int], ...]]] = {}
_cache_lock = threading.Lock()
_install_lock = threading.Lock()


def _encode_qname(host: str) -> bytes:
    labels = host.rstrip(".").encode("idna").split(b".")
    if not labels or any(not label or len(label) > 63 for label in labels):
        raise ValueError("invalid DNS hostname")
    return b"".join(bytes((len(label),)) + label for label in labels) + b"\0"


def _skip_name(packet: bytes, offset: int) -> int:
    """Return the offset after a possibly compressed DNS name."""
    while offset < len(packet):
        length = packet[offset]
        if length == 0:
            return offset + 1
        if length & 0xC0 == 0xC0:
            if offset + 1 >= len(packet):
                raise ValueError("truncated DNS compression pointer")
            return offset + 2
        if length & 0xC0:
            raise ValueError("invalid DNS label")
        offset += 1 + length
    raise ValueError("truncated DNS name")


def _query_server(host: str, qtype: int, server: str) -> tuple[list[str], int]:
    """Ask one numeric DNS server for A (1) or AAAA (28) records."""
    query_id = secrets.randbits(16)
    question = _encode_qname(host) + struct.pack("!HH", qtype, 1)
    packet = struct.pack("!HHHHHH", query_id, 0x0100, 1, 0, 0, 0) + question
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(_DNS_TIMEOUT_S)
        sock.sendto(packet, (server, 53))
        response, peer = sock.recvfrom(4096)

    # Ignore unexpected packets and malformed/error responses; the caller
    # proceeds to the next resolver or the OS resolver.
    if peer[0] != server or peer[1] != 53 or len(response) < 12 or response[:2] != struct.pack("!H", query_id):
        return [], 0
    _ident, flags, questions, answers, _authority, _additional = struct.unpack(
        "!HHHHHH", response[:12]
    )
    if not (flags & 0x8000) or flags & 0x0200 or (flags & 0x000F) != 0:
        return [], 0
    offset = 12
    try:
        for _ in range(questions):
            offset = _skip_name(response, offset) + 4
        addresses: list[str] = []
        ttls: list[int] = []
        for _ in range(answers):
            offset = _skip_name(response, offset)
            if offset + 10 > len(response):
                return [], 0
            record_type, record_class, ttl, length = struct.unpack(
                "!HHIH", response[offset:offset + 10]
            )
            offset += 10
            data = response[offset:offset + length]
            if len(data) != length:
                return [], 0
            offset += length
            expected_len = 4 if qtype == 1 else 16
            if record_class == 1 and record_type == qtype and length == expected_len:
                addresses.append(str(ipaddress.ip_address(data)))
                ttls.append(ttl)
        return addresses, min(ttls, default=0)
    except (IndexError, struct.error, ValueError):
        return [], 0


def _resolve_tunnel(host: str) -> tuple[tuple[int, int], ...]:
    """Resolve a tunnel host via primary then secondary Cloudflare DNS."""
    canonical = host.rstrip(".").lower()
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(canonical)
        if cached and cached[0] > now:
            return cached[1]

    found: list[tuple[int, int]] = []
    ttl_values: list[int] = []
    qtypes = (1, 28)
    for qtype in qtypes:
        for server in DNS_SERVERS:
            try:
                addresses, ttl = _query_server(canonical, qtype, server)
            except OSError:
                continue
            family = socket.AF_INET if qtype == 1 else socket.AF_INET6
            found.extend((family, address) for address in addresses)
            if addresses and ttl > 0:
                ttl_values.append(ttl)
            # For each record family, use the first resolver that answers.
            if addresses:
                break

    result = tuple(found)
    if result:
        cache_for = min(_CACHE_MAX_S, max(5, min(ttl_values, default=30)))
        with _cache_lock:
            if len(_cache) >= 256:
                _cache.clear()
            _cache[canonical] = (time.monotonic() + cache_for, result)
    return result


def _app_getaddrinfo(
    host, port, family=0, type=0, proto=0, flags=0, *,
    system_getaddrinfo: Callable = _SYSTEM_GETADDRINFO,
):
    """Resolve Quick Tunnel names with Cloudflare DNS, without OS changes."""
    if not isinstance(host, str) or not host.lower().rstrip(".").endswith(_TUNNEL_SUFFIX):
        return system_getaddrinfo(host, port, family, type, proto, flags)

    records = _resolve_tunnel(host)
    if records:
        results = []
        for record_family, address in records:
            if family not in (0, socket.AF_UNSPEC, record_family):
                continue
            try:
                results.extend(system_getaddrinfo(
                    address, port, record_family, type, proto,
                    flags | getattr(socket, "AI_NUMERICHOST", 0),
                ))
            except OSError:
                continue
        if results:
            return results

    # Fallback is app-local and only used when both explicit resolvers fail.
    return system_getaddrinfo(host, port, family, type, proto, flags)


def install() -> None:
    """Install the resolver for this Python process, idempotently."""
    with _install_lock:
        if socket.getaddrinfo is not _app_getaddrinfo:
            socket.getaddrinfo = _app_getaddrinfo
