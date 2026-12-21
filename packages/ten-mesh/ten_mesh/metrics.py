"""Local performance probes. Results are observations, never benchmark claims."""
from __future__ import annotations

import statistics
import time
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ProbeResult:
    samples: int
    failures: int
    rtt_ms: float
    jitter_ms: float
    throughput_mbps: float

    @property
    def packet_loss(self) -> float:
        return self.failures / self.samples if self.samples else 1.0


def probe_session(session, *, samples=5, payload_bytes=1024) -> ProbeResult:
    """Measure an open local session; no external bandwidth is inferred."""
    if samples < 1 or payload_bytes < 1 or payload_bytes > 64 * 1024:
        raise ValueError("samples must be positive and payload_bytes at most 64 KiB")
    rtts = []
    failures = 0
    total_bytes = 0
    for _ in range(samples):
        payload = b"x" * payload_bytes
        started = time.perf_counter()
        try:
            response = session.send(payload)
            if response != payload:
                failures += 1
                continue
            elapsed = max(time.perf_counter() - started, 1e-9)
            rtts.append(elapsed * 1000)
            total_bytes += payload_bytes * 2
        except Exception:
            failures += 1
    if not rtts:
        return ProbeResult(samples, failures, 0.0, 0.0, 0.0)
    elapsed_s = sum(rtts) / 1000
    return ProbeResult(
        samples=samples, failures=failures,
        rtt_ms=statistics.mean(rtts),
        jitter_ms=statistics.pstdev(rtts) if len(rtts) > 1 else 0.0,
        throughput_mbps=(total_bytes * 8 / elapsed_s) / 1_000_000,
    )
