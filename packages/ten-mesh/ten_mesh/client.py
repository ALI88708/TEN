"""High-level adaptive client and explicit secure route migration."""
from __future__ import annotations

from .models import PrivacyLevel, Route
from .route import MeshSession, open_direct, open_multi
from .routing import AdaptiveRouteEngine, RouteStabilizer


class MeshClient:
    def __init__(self, identity, directory, *, engine=None, stabilizer=None):
        self.identity = identity
        self.directory = directory
        self.engine = engine or AdaptiveRouteEngine(directory)
        self.stabilizer = stabilizer or RouteStabilizer()

    def connect(self, endpoint_id: str, privacy: PrivacyLevel, *, workload="control", direct_metrics=None) -> MeshSession:
        route = self.engine.choose(
            endpoint_id, privacy, workload=workload, direct_metrics=direct_metrics,
        )
        return self.open_route(route)

    def open_route(self, route: Route) -> MeshSession:
        if route.kind == "direct":
            return open_direct(self.identity, self.directory, route)
        return open_multi(self.identity, self.directory, route)

    def migrate_if_beneficial(
        self, previous: MeshSession, replacement: Route, *, now: float,
        current_failed=False,
    ) -> MeshSession:
        if not self.stabilizer.should_migrate(
            previous.route, replacement, now=now, current_failed=current_failed,
        ):
            return previous
        return self.migrate(previous, replacement)

    def migrate(self, previous: MeshSession, replacement: Route) -> MeshSession:
        """Establish the new authenticated session before closing the old one."""
        session = self.open_route(replacement)
        previous.close()
        return session
