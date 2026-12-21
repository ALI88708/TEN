# MESH Local Benchmark Results

Executed with `tools/mesh/local_benchmark.py` on **one Windows host**. This is a
local single-host benchmark, not a distributed/provider comparison.

## Environment and method

- Windows 10 10.0.19044, Python 3.14.6, 4 logical CPUs.
- Interactive: 10 × 64-byte echo messages per case.
- Bulk: 3 × 65,536-byte echo messages per case.
- Metrics: connection setup, RTT mean, jitter (population deviation),
  bidirectional echo throughput, reconnect setup, and process CPU time.
- Direct TLS uses a self-signed local TLS echo server for transport reference;
  it is **not an identity-equivalent comparison**.
- Raw output: `docs/mesh/benchmark-results.json`.

## Actual results

| Case | Setup (ms) | RTT (ms) | Jitter (ms) | Bulk (Mbps) | Reconnect (ms) | Failures |
|---|---:|---:|---:|---:|---:|---:|
| Direct TLS | 50.087 | 0.229 | 0.065 | 944.209 | 5.068 | 0 |
| MESH Direct | 20.816 | 0.367 | 0.017 | 168.309 | 5.957 | 0 |
| MESH Two-Hop | 27.011 | 0.824 | 0.127 | 82.473 | 17.342 | 0 |
| MESH Three-Hop | 28.643 | 1.042 | 0.049 | 67.754 | 23.992 | 0 |

Total measured process CPU time for the benchmark run: **0.5625 seconds**.
These values describe this run only and are not expected Internet results.

## NOT RUN

- Independent-host, real-provider and multi-container benchmarks.
- Tor or WireGuard comparison.
- RAM usage comparison and per-relay production cost.
- Large multi-GB files and sustained concurrent-session limits.
- Network-induced latency/jitter/loss profiles.
- Route-migration downtime measurement.
- Ten-OS/VM/VNC/Terminal/QCOW2 production workloads.

No claim of superiority over Direct TLS, Tor or WireGuard is made.
