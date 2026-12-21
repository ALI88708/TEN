"""Run a MESH relay/endpoint on an independent host (manual test harness).

Examples (after adjusting directory.json on each host):
  python tools/mesh/run_node.py init --identity relay-a.json --host 0.0.0.0 --port 7101
  python tools/mesh/run_node.py run --identity relay-a.json --directory directory.json

No private key is printed. This harness does not prove independent-host success;
it only makes that test repeatable when the infrastructure is available.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from ten_mesh.directory import NodeDirectory
from ten_mesh.identity import NodeIdentity
from ten_mesh.relay import RelayServer
from ten_mesh.route import MeshApplication


def main() -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    init.add_argument("--identity", required=True)
    init.add_argument("--host", default="0.0.0.0")
    init.add_argument("--port", type=int, required=True)
    run = sub.add_parser("run")
    run.add_argument("--identity", required=True)
    run.add_argument("--directory", required=True)
    run.add_argument("--endpoint", action="store_true")
    args = parser.parse_args()

    if args.command == "init":
        identity = NodeIdentity(host=args.host, port=args.port)
        identity.save_private(args.identity)
        print(json.dumps(identity.descriptor(), indent=2))
        return 0

    identity = NodeIdentity.load_private(args.identity)
    descriptors = json.loads(Path(args.directory).read_text(encoding="utf-8"))
    directory = NodeDirectory()
    for descriptor in descriptors:
        directory.register(descriptor, trusted=True)
    application = MeshApplication(identity, directory) if args.endpoint else None
    server = RelayServer(identity, directory, application=application)
    server.start()
    print(json.dumps({"node_id": identity.node_id, "host": identity.host,
                      "port": identity.port, "state": "listening"}))
    try:
        server._stop.wait()
    except KeyboardInterrupt:
        server.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
