# MESH test harnesses

## All tests (unit + real loopback + real multi-process)

```powershell
cd packages/ten-mesh
python -m pytest -o addopts="" --no-header -p no:cacheprovider -q --timeout=120
```

The `multiprocess` tests start separate operating-system processes on one host.
They are **not** independent-host or real-provider tests.

## Local benchmark

From the repository root:

```powershell
$env:PYTHONPATH = "packages/ten-mesh"
python tools/mesh/local_benchmark.py --output docs/mesh/benchmark-results.json
```

The script writes actual results; it does not generate expected values.

## Independent-host harness (NOT executed here)

On each Linux/Windows node, make `packages/ten-mesh` importable and initialize an
identity with a unique reachable port:

```sh
python tools/mesh/run_node.py init --identity relay-a.json --host 0.0.0.0 --port 7101
```

The command prints only the public descriptor. The identity file is unencrypted
and intended for testing only. Repeat for A/B/C and the Runtime endpoint. Merge
those descriptors into `directory.json` on every host, then run:

```sh
python tools/mesh/run_node.py run --identity relay-a.json --directory directory.json
python tools/mesh/run_node.py run --identity endpoint.json --directory directory.json --endpoint
```

Use a Controller client with the same directory to run direct/two-hop/three-hop
and failure/migration tests. This requires firewall/NAT reachability, production
key custody and revocation propagation that are not implemented in this phase.
Do not claim independent-host success from running these commands locally.
