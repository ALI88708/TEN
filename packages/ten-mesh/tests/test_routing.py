"""Adaptive routing: privacy is a hard gate, never a performance tradeoff."""
from __future__ import annotations

import pytest

from ten_mesh.directory import NodeDirectory
from ten_mesh.identity import NodeIdentity
from ten_mesh.models import MeshError, NodeMetrics, PrivacyLevel
from ten_mesh.routing import AdaptiveRouteEngine


def directory():
    return NodeDirectory()


def add(directory, name, *, provider="a", trust="standard", available=True, metrics=None):
    identity = NodeIdentity(host=name, port=7000)
    descriptor = identity.descriptor(provider=provider, trust=trust)
    directory.register(
        descriptor, trusted=True, trust=trust,
        independence_attested=(trust == "verified"),
    )
    directory.update_health(descriptor["node_id"], available=available,
                            metrics=metrics or NodeMetrics())
    return descriptor["node_id"]


def test_direct_wins_for_performance_when_secure_and_fast():
    d = directory()
    add(d, "relay-a")
    endpoint = add(d, "endpoint")
    route = AdaptiveRouteEngine(d).choose(
        endpoint, PrivacyLevel.PERFORMANCE,
        direct_metrics=NodeMetrics(rtt_ms=5, packet_loss=0),
    )
    assert route.kind == "direct"


def test_private_never_falls_back_to_direct_even_when_direct_is_faster():
    d = directory()
    add(d, "relay-a")
    add(d, "relay-b")
    endpoint = add(d, "endpoint")
    route = AdaptiveRouteEngine(d).choose(
        endpoint, PrivacyLevel.PRIVATE,
        direct_metrics=NodeMetrics(rtt_ms=1),
    )
    assert route.kind == "multi" and len(route.relay_ids) == 2


def test_maximum_requires_three_verified_relays_and_diversity():
    d = directory()
    add(d, "a", provider="one", trust="verified")
    add(d, "b", provider="two", trust="verified")
    add(d, "c", provider="three", trust="verified")
    endpoint = add(d, "endpoint")
    route = AdaptiveRouteEngine(d).choose(endpoint, PrivacyLevel.MAXIMUM)
    assert route.kind == "multi" and len(route.relay_ids) == 3
    assert len(set(route.relay_ids)) == 3


def test_maximum_fails_closed_without_enough_trusted_diverse_relays():
    d = directory()
    add(d, "a", provider="one", trust="verified")
    add(d, "b", provider="one", trust="verified")
    add(d, "c", provider="one", trust="standard")
    endpoint = add(d, "endpoint")
    with pytest.raises(MeshError) as exc:
        AdaptiveRouteEngine(d).choose(endpoint, PrivacyLevel.MAXIMUM)
    assert exc.value.code == "NO_SECURE_ROUTE"


def test_congested_or_unavailable_relays_are_not_selected():
    d = directory()
    add(d, "slow", metrics=NodeMetrics(rtt_ms=300, load=0.99))
    add(d, "down", available=False)
    good_a = add(d, "good-a", metrics=NodeMetrics(rtt_ms=20, load=0.1))
    good_b = add(d, "good-b", metrics=NodeMetrics(rtt_ms=25, load=0.1))
    endpoint = add(d, "endpoint")
    route = AdaptiveRouteEngine(d).choose(endpoint, PrivacyLevel.PRIVATE)
    assert route.relay_ids == (good_a, good_b)


def test_interactive_and_bulk_workloads_use_different_metrics():
    d = directory()
    low_rtt = add(d, "low-rtt", metrics=NodeMetrics(rtt_ms=5, throughput_mbps=20))
    high_rtt = add(d, "high-rtt", metrics=NodeMetrics(rtt_ms=80, throughput_mbps=500))
    add(d, "third")
    endpoint = add(d, "endpoint")
    engine = AdaptiveRouteEngine(d)
    interactive = engine.choose(endpoint, PrivacyLevel.PRIVATE, workload="interactive")
    bulk = engine.choose(endpoint, PrivacyLevel.PRIVATE, workload="bulk")
    assert interactive.relay_ids[0] == low_rtt
    assert bulk.relay_ids[0] == high_rtt


def test_revoked_node_cannot_return_through_route_manipulation():
    d = directory()
    revoked = add(d, "a")
    add(d, "b")
    endpoint = add(d, "endpoint")
    d.revoke(revoked)
    with pytest.raises(MeshError):
        AdaptiveRouteEngine(d).choose(endpoint, PrivacyLevel.PRIVATE)


def test_revoked_or_unavailable_endpoint_is_not_selected():
    d = directory()
    add(d, "a")
    add(d, "b")
    endpoint = add(d, "endpoint")
    d.revoke(endpoint)
    with pytest.raises(MeshError):
        AdaptiveRouteEngine(d).choose(endpoint, PrivacyLevel.PERFORMANCE)


def test_balanced_uses_multi_hop_only_when_direct_is_unsuitable():
    d = directory()
    add(d, "a")
    add(d, "b")
    endpoint = add(d, "endpoint")
    engine = AdaptiveRouteEngine(d)
    assert engine.choose(endpoint, PrivacyLevel.BALANCED,
                         direct_metrics=NodeMetrics(rtt_ms=20)).kind == "direct"
    assert engine.choose(endpoint, PrivacyLevel.BALANCED,
                         direct_metrics=NodeMetrics(rtt_ms=20, packet_loss=0.2)).kind == "multi"
