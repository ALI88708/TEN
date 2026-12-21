"""Per-session TLS identity for the user-owned relay (frps/frpc).

frp enables TLS by default, but without a trust source frpc does NOT verify the
server certificate — encryption without authentication. TEN therefore issues a
throwaway CA plus a server certificate for every relay session:

  * frps gets ``transport.tls.force = true`` and the server cert/key, so no
    plaintext frpc connection is ever accepted.
  * the controller exports the CA to the runtime, and frpc pins it through
    ``transport.tls.trustedCaFile`` + ``serverName``. The relay token still
    authenticates the session itself.

Everything is temporary: files live in a private directory and are deleted when
the relay stops. No certificate or key is ever logged or persisted elsewhere.
"""
from __future__ import annotations

import ipaddress
import os
import stat
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

SERVER_NAME = "ten-relay.local"


class RelayTlsError(RuntimeError):
    """The per-session relay identity could not be created."""


@dataclass(frozen=True, slots=True)
class RelayTlsMaterial:
    directory: Path
    ca_path: Path
    cert_path: Path
    key_path: Path
    server_name: str

    def ca_base64(self) -> str:
        import base64

        return base64.b64encode(self.ca_path.read_bytes()).decode()

    def cleanup(self) -> None:
        import shutil

        shutil.rmtree(self.directory, ignore_errors=True)


def generate_session_tls(
    directory: Path | None = None,
    *,
    server_name: str = SERVER_NAME,
    host: str = "",
    valid_hours: int = 48,
) -> RelayTlsMaterial:
    """Create a CA + server certificate for one relay session."""
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise RelayTlsError(
            "The 'cryptography' package is required for authenticated relay TLS. "
            "Install ten-controller with its dependencies."
        ) from exc

    directory = directory or Path(tempfile.mkdtemp(prefix="ten-relay-tls-"))
    directory.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(directory, stat.S_IRWXU)
    except OSError:
        pass

    now = datetime.now(UTC)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "TEN Relay CA")])
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(hours=valid_hours))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, content_commitment=False,
                key_encipherment=False, data_encipherment=False,
                key_agreement=False, key_cert_sign=True, crl_sign=True,
                encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
        .sign(ca_key, hashes.SHA256())
    )

    server_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    san: list[x509.GeneralName] = [x509.DNSName(server_name)]
    if host:
        try:
            san.append(x509.IPAddress(ipaddress.ip_address(host)))
        except ValueError:
            san.append(x509.DNSName(host))
    server_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, server_name)]))
        .issuer_name(ca_cert.subject)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(hours=valid_hours))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .add_extension(
            x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )

    ca_path = directory / "ca.pem"
    cert_path = directory / "server.pem"
    key_path = directory / "server.key"
    ca_path.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    cert_path.write_bytes(server_cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        server_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    for path in (ca_path, cert_path, key_path):
        try:
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass

    return RelayTlsMaterial(
        directory=directory,
        ca_path=ca_path,
        cert_path=cert_path,
        key_path=key_path,
        server_name=server_name,
    )
