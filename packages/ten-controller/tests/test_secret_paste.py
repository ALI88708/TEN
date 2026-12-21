"""Pasting the notebook-printed API key into the Controller (managed flow).

The API key printed once by the notebook IS the session secret (docs/api-keys.md):
same 32 bytes, same base64url format as the Controller's display format. These
tests cover the tolerant parser behind Connection → Paste Key.
"""
from __future__ import annotations

import pytest

from tek_controller.crypto import (
    generate_secret,
    pairing_nonce,
    parse_secret_text,
    secret_from_str,
    secret_to_str,
)


def test_pastes_the_raw_api_key_format():
    # Exactly what the notebook prints after "api_key = " (base64url, no pad).
    key = "hs2JDeZB7IJoUF00XxA2OvNlZ7lL2kN-3G2xxZ4rFRg"
    secret = parse_secret_text(key)
    assert len(secret) == 32
    # Pasting the key must produce the pair code the runtime prints.
    assert len(pairing_nonce(secret)) == 6


def test_pastes_a_full_notebook_line_with_label_and_spacing():
    line = "  api_key    = hs2JDeZB7IJoUF00XxA2OvNlZ7lL2kN-3G2xxZ4rFRg"
    secret = parse_secret_text(line)
    assert len(secret) == 32


def test_pastes_multiline_terminal_output_with_newlines():
    text = "\napi_key = hs2JDeZB7IJoUF00XxA2OvNlZ7lL2kN-3G2xxZ4rFRg\n"
    secret = parse_secret_text(text)
    assert len(secret) == 32


def test_round_trips_the_controller_display_format():
    original = generate_secret()
    assert parse_secret_text(secret_to_str(original)) == original


def test_accepts_padded_base64url():
    import base64

    raw = generate_secret()
    padded = base64.urlsafe_b64encode(raw).decode("ascii")  # keeps '=' padding
    assert parse_secret_text(padded) == raw


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   \n  ",
        "not-a-secret",
        "QUJDRA",  # valid b64url but only 4 bytes
        "a" * 40,  # right shape, decodes to 30 bytes (must be exactly 32)
    ],
)
def test_rejects_non_secrets_with_a_clear_message(bad):
    with pytest.raises(ValueError) as excinfo:
        parse_secret_text(bad)
    message = str(excinfo.value)
    assert "API key" in message or "Clipboard" in message


def test_pair_code_stable_for_a_given_key():
    key = "hs2JDeZB7IJoUF00XxA2OvNlZ7lL2kN-3G2xxZ4rFRg"
    assert pairing_nonce(parse_secret_text(key)) == pairing_nonce(
        secret_from_str(key)
    )
