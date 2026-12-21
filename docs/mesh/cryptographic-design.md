# MESH Cryptographic Design

## Primitive choices

The prototype uses `pyca/cryptography`, not home-grown primitives:

- **Ed25519** for long-term node identities and transcript/descriptor signatures.
- **X25519** for fresh ephemeral ECDH on every link/E2E session and sealed extend.
- **HKDF-SHA256** for directional key separation with distinct info labels.
- **ChaCha20-Poly1305** for authenticated encryption and integrity.

TLS 1.3/QUIC/WireGuard are reference architectures, not claimed dependencies.
The custom prototype framing requires independent protocol review before
production. TEN's API key is never used as a traffic key.

## Handshake

Client and server exchange fresh X25519 public keys, random nonces, node IDs,
timestamps and Ed25519 signatures. The server signs the complete client/server
transcript. Peers are checked against signed, pinned descriptors. ECDH plus the
transcript feeds HKDF, yielding separate client→server and server→client keys.
Fresh handshakes provide forward secrecy for this model; compromise of a static
identity key does not reveal old ephemeral sessions.

## Frames and replay protection

Each direction has an independent key and a strictly increasing 64-bit sequence.
The nonce is four zero bytes plus that sequence, and the sequence is included in
the AEAD associated data. Receivers accept exactly the next sequence, once.
Frames are capped at 1 MiB and handshakes at 64 KiB. Tampering, replay, reorder,
wrong keys, stale handshakes, and expired sessions fail closed.

## Sealed route extension

A fresh ephemeral X25519 exchange is made with the intended relay's public
encryption key. The plaintext command, sender, timestamp and signature are AEAD
encrypted. Earlier relays forward the sealed package without decrypting it. The
intended relay verifies the sender against the directory and a 30-second window.
Next-node identities come from the directory rather than attacker-supplied
addresses.

## E2E application sessions

After route setup, Controller and Runtime repeat the ephemeral authenticated
handshake inside route data frames. Relays forward these frames but do not hold
the E2E keys. Application bytes are encrypted again inside that E2E channel.
Reconnection/migration always uses fresh ephemeral keys and sequence state.
Sessions have a one-hour default TTL. There is no silent long-term traffic-key
rotation in this prototype; secure reconnection replaces the whole session.

## Remaining cryptographic work

Independent protocol review, production key storage/rotation policy, DoS-resistant
handshake scheduling, formal downgrade analysis, and interoperability with a
standard transport are required. No post-quantum or anonymity claim is made.
