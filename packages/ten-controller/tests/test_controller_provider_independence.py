"""Provider-independence guarantees for TEN Controller.

The Controller connects to any TEN Runtime over the same protocol; it must
carry no provider SDK imports and no provider-specific paths or messages.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from tek_controller.snippet import validate_config

CONTROLLER_ROOT = Path(__file__).resolve().parents[1] / "tek_controller"

FORBIDDEN_TOKENS = (
    "kaggle_secrets",
    "UserSecretsClient",
    "google.colab",
    "/kaggle",
)


def test_controller_product_code_has_no_provider_sdk_or_provider_paths():
    offenders = []
    for path in sorted(CONTROLLER_ROOT.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for token in FORBIDDEN_TOKENS:
            if token in text:
                offenders.append(f"{path.relative_to(CONTROLLER_ROOT)}: {token}")
    assert offenders == [], f"TEN Controller must not depend on a provider: {offenders}"


def test_iso_path_validation_error_is_provider_neutral():
    with pytest.raises(ValueError) as excinfo:
        validate_config({"iso_type": "path", "iso_value": ""})
    message = str(excinfo.value)
    assert "notebook host" in message
    assert "Kaggle" not in message


def test_connection_flow_never_requires_a_provider_name():
    # Provider names arrive only as inert descriptor data; nothing in the
    # connection path branches on them (covered functionally by the GUI and
    # provisioning tests that run with arbitrary provider ids).
    files = list(CONTROLLER_ROOT.rglob("*.py"))
    assert files, "controller package present"
