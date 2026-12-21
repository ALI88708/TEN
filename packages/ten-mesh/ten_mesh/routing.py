"""Deterministic adaptive routing with hard privacy/security gates."""
from __future__ import annotations

import itertools
from statistics import mean

from .directory import NodeDirectory
from .models import MeshError, NodeMetrics, PrivacyLevel, Route


class RouteStabilizer:
    """Hysteresis + cooldown to prevent route flapping on noisy metrics."""

    def __init__(self, *, cooldown_s=60.0, min_improvement=0.2):
        self.cooldown_s = float(cooldown_s)
        self.min_improvement = float(min_improvement)
        self._last_migration: dict[str, float] = {}

    def should_migrate(self, current: Route, candidate: Route, *, now: float, current_failed=False) -> bool:
        if current.relay_ids == candidate.relay_ids and current.kind == candidate.kind:
            return False
        improvement = current.score - candidate.score
        threshold = max(5.0, abs(current.score) * self.min_improvement)
        if not current_failed and improvement < threshold:
            return False
        last = self._last_migration.get(current.endpoint_id)
        if not current_failed and last is not None and now - last < self.cooldown_s:
            return False
        self._last_migration[current.endpoint_id] = now
        return True


class AdaptiveRouteEngine:
    def __init__(self, directory: NodeDirectory, *, max_relays_considered=6):
        self.directory = directory
        self.max_relays_considered = max_relays_considered

    def choose(
        self,
        endpoint_id: str,
        privacy: PrivacyLevel,
        *,
        workload: str = "control",
        direct_metrics: NodeMetrics | None = None,
    ) -> Route:
        self.directory.require_available(endpoint_id)
        if workload not in ("control", "interactive", "bulk"):
            raise MeshError("BAD_WORKLOAD", "Workload must be control, interactive or bulk.")
        direct_metrics = direct_metrics or NodeMetrics()
        direct_allowed = privacy in (PrivacyLevel.PERFORMANCE, PrivacyLevel.BALANCED)
        direct_usable = self._direct_usable(direct_metrics, privacy)
        if direct_allowed and direct_usable:
            return Route(
                "direct", endpoint_id,
                reason=f"{privacy.value}: direct route meets the privacy and health policy",
            )

        required = {
            PrivacyLevel.PERFORMANCE: 1,
            PrivacyLevel.BALANCED: 2,
            PrivacyLevel.PRIVATE: 2,
            PrivacyLevel.MAXIMUM: 3,
        }[privacy]
        relays = [
            node for node in self.directory.available_relays()
            if node["descriptor"]["node_id"] != endpoint_id
            and node["metrics"].load < 0.95
            and node["metrics"].packet_loss < 0.25
        ]
        if privacy is PrivacyLevel.MAXIMUM:
            relays = [node for node in relays if node["trust"] == "verified"]
        relays.sort(key=lambda node: self._path_score((node,), workload))
        relays = relays[: self.max_relays_considered]

        best = None
        for candidate in itertools.permutations(relays, required):
            if privacy is PrivacyLevel.MAXIMUM:
                attested_providers = {
                    node["descriptor"]["provider"] for node in candidate
                    if node["independence_attested"]
                }
                if len(attested_providers) < 2:
                    continue
            score = self._path_score(candidate, workload)
            if best is None or score < best[0]:
                best = (score, candidate)
        if best is None:
            raise MeshError(
                "NO_SECURE_ROUTE",
                f"No route satisfies {privacy.value}; direct downgrade is forbidden by policy.",
            )
        score, candidate = best
        return Route(
            "multi", endpoint_id,
            relay_ids=tuple(node["descriptor"]["node_id"] for node in candidate),
            score=score,
            reason=f"{privacy.value}/{workload}: best eligible route; privacy gates applied first",
        )

    @staticmethod
    def _direct_usable(metrics: NodeMetrics, privacy: PrivacyLevel) -> bool:
        if metrics.load >= 0.95 or metrics.packet_loss >= 0.25:
            return False
        if privacy is PrivacyLevel.BALANCED:
            return metrics.rtt_ms <= 300 and metrics.packet_loss <= 0.05
        return True  # Performance allows direct, but still requires a live route

    @staticmethod
    def _path_score(candidate, workload: str) -> float:
        rtt = mean(node["metrics"].rtt_ms for node in candidate)
        throughput = mean(node["metrics"].throughput_mbps for node in candidate)
        loss = mean(node["metrics"].packet_loss for node in candidate)
        jitter = mean(node["metrics"].jitter_ms for node in candidate)
        load = mean(node["metrics"].load for node in candidate)
        instability = mean(1 - node["metrics"].stability for node in candidate)
        if workload == "interactive":
            return rtt + 2 * jitter + 1000 * loss + 200 * load + 300 * instability
        if workload == "bulk":
            return -throughput + 0.2 * rtt + 2000 * loss + 200 * load + 300 * instability
        return rtt + 2000 * loss + 300 * load + 500 * instability
