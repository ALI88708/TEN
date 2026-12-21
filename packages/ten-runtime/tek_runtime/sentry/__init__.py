"""TEN SENTRY: secure guest egress with fail-closed network isolation."""
from .capabilities import SentryCapabilities, detect_capabilities
from .gateway import GatewayConfig, SentryGateway
from .models import SentryError
from .policy import SentryPolicy, SentryPolicyError

__all__ = [
    "GatewayConfig", "SentryCapabilities", "SentryError", "SentryGateway",
    "SentryPolicy", "SentryPolicyError", "detect_capabilities",
]
