# MESH Performance Design

The adaptive engine separates workload classes instead of assuming one best
route:

- Interactive/VNC/terminal: RTT and jitter dominate.
- Bulk/QCOW2/file transfer: throughput dominates, with loss/stability penalties.
- Control: loss and stability dominate, with RTT as a secondary factor.

`metrics.probe_session()` measures an open local session using bounded samples:
RTT mean, jitter (population deviation), failed/total ratio, and bidirectional
payload throughput. Results can update directory health so route selection uses
observed values rather than static preferences.

## Current evidence

Only correctness of the local probe is tested. No benchmark against Direct TLS,
Tor, WireGuard, another provider, or a multi-server path was performed. No
latency, throughput, CPU, memory, or packet-loss superiority is claimed.

## Required real-world benchmark

Use the same route, payload, session duration, and network conditions for Direct
TLS, MESH direct, MESH multi-hop, WireGuard and Tor (if tested). Record RTT,
jitter, throughput, packet loss, reconnect time, CPU and memory, and separately
report interactive versus bulk results. Include relay hosting cost and privacy
tradeoffs in the comparison.
