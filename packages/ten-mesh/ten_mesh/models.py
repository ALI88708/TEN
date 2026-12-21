"""Shared MESH models. No API key material is accepted by these models."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class MeshError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class PrivacyLevel(str, Enum):
    PERFORMANCE = "performance"
    BALANCED = "balanced"
    PRIVATE = "private"
    MAXIMUM = "maximum"


@dataclass(frozen=True, slots=True)
class NodeMetrics:
    rtt_ms: float = 100.0
    throughput_mbps: float = 100.0
    packet_loss: float = 0.0
    jitter_ms: float = 10.0
    load: float = 0.0                 # 0..1
    stability: float = 1.0            # 0..1 observed, not a trust score

    def __post_init__(self):
        if self.rtt_ms < 0 or self.throughput_mbps < 0 or self.jitter_ms < 0:
            raise ValueError("Metrics cannot be negative.")
        for value in (self.packet_loss, self.load, self.stability):
            if not 0 <= value <= 1:
                raise ValueError("Loss, load and stability must be between 0 and 1.")


@dataclass(frozen=True, slots=True)
class Route:
    kind: str                         # direct | multi
    endpoint_id: str
    relay_ids: tuple[str, ...] = ()
    score: float = 0.0
    reason: str = ""

    def __post_init__(self):
        if self.kind not in ("direct", "multi"):
            raise ValueError("Route kind must be direct or multi.")
        if self.kind == "direct" and self.relay_ids:
            raise ValueError("Direct routes cannot contain relays.")
        if self.kind == "multi" and not self.relay_ids:
            raise ValueError("Multi-hop routes need at least one relay.")
