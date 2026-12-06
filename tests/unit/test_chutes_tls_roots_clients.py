"""Which trust store the guest's clients use for Chutes hosts.

The log shipper, the system manager's validator calls and cosign runs against the Chutes
registry trust the Chutes root certificates and nothing else. cosign runs that also talk to
another registry keep the default store.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

import sek8s.clients.cosign as cosign_mod
from sek8s.clients.cosign import _cosign_env
from sek8s.config import CosignVerificationConfig, cache_config
from sek8s.log_shipper.agent import build_ssl_context
from sek8s.log_shipper.config import LogShipperConfig
from sek8s.system_manager.cache import util as cache_util

REPO = Path(__file__).resolve().parents[2]
ROOTS_DIR = REPO / "ansible/guest/roles/chutes-tls-roots/files/roots"
ROOT_NAMES = {"Go Daddy Root Certificate Authority - G2", "GoDaddy TLS Root CA - R1"}


def _trusted_names(context):
    return {
        dict(pair[0] for pair in cert["subject"])["commonName"]
        for cert in context.get_ca_certs()
    }


@pytest.fixture
def roots(tmp_path):
    """The roots file as the role installs it: every source certificate, in one file."""
    path = tmp_path / "tls" / "chutes-roots.crt"
    path.parent.mkdir()
    path.write_bytes(b"".join(f.read_bytes() for f in sorted(ROOTS_DIR.iterdir())))
    return path


@pytest.fixture
def client_leaf(tmp_path):
    """A throwaway client certificate and key, as files."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "client")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "client.crt", tmp_path / "client.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


def test_log_shipper_trusts_the_chutes_roots_only(client_leaf, roots):
    cert_path, key_path = client_leaf
    config = LogShipperConfig(
        SEK8S_MTLS_CLIENT_CERT=str(cert_path),
        SEK8S_MTLS_CLIENT_KEY=str(key_path),
        CHUTES_TLS_ROOTS=str(roots),
    )

    assert _trusted_names(build_ssl_context(config)) == ROOT_NAMES


def test_log_shipper_does_not_start_without_the_roots_file(client_leaf, tmp_path):
    cert_path, key_path = client_leaf
    config = LogShipperConfig(
        SEK8S_MTLS_CLIENT_CERT=str(cert_path),
        SEK8S_MTLS_CLIENT_KEY=str(key_path),
        CHUTES_TLS_ROOTS=str(tmp_path / "absent.crt"),
    )

    with pytest.raises(OSError):
        build_ssl_context(config)


def test_validator_calls_trust_the_chutes_roots_only(monkeypatch, roots):
    monkeypatch.setattr(cache_config, "tls_roots_path", roots)

    assert _trusted_names(cache_util._validator_ssl_context()) == ROOT_NAMES


CHUTES_IMAGE = "registry.chutes.ai/owner/app@sha256:" + "a" * 64


def _config(signature_repository=None):
    return CosignVerificationConfig(
        verification_method="key", signature_repository=signature_repository
    )


@pytest.mark.parametrize(
    "signature_repository", [None, "registry.chutes.ai/signatures"]
)
def test_cosign_run_against_the_chutes_registry_uses_the_roots(
    monkeypatch, roots, signature_repository
):
    monkeypatch.setattr(cosign_mod, "_CHUTES_TLS_ROOTS", roots)

    env = _cosign_env(CHUTES_IMAGE, _config(signature_repository))

    assert env["SSL_CERT_FILE"] == str(roots)
    assert env["SSL_CERT_DIR"] == str(roots.parent)


@pytest.mark.parametrize(
    "image, signature_repository",
    [
        ("docker.io/library/busybox:1", "registry.chutes.ai/signatures"),
        ("nvcr.io/nvidia/gpu-operator:v1", "registry.chutes.ai/signatures"),
        ("docker.io/library/busybox:1", None),
        (CHUTES_IMAGE, "other.example/signatures"),
        ("registry.chutes.ai.example/owner/app:1", None),
    ],
)
def test_cosign_run_that_talks_to_another_registry_keeps_the_default_store(
    monkeypatch, roots, image, signature_repository
):
    monkeypatch.setattr(cosign_mod, "_CHUTES_TLS_ROOTS", roots)
    monkeypatch.delenv("SSL_CERT_FILE", raising=False)
    monkeypatch.setattr(
        cosign_mod,
        "_COSIGN_ENV",
        {
            k: v
            for k, v in cosign_mod._COSIGN_ENV.items()
            if not k.startswith("SSL_CERT")
        },
    )

    env = _cosign_env(image, _config(signature_repository))

    assert "SSL_CERT_FILE" not in env and "SSL_CERT_DIR" not in env


def test_cosign_points_at_the_roots_even_when_the_file_is_absent(monkeypatch, tmp_path):
    absent = tmp_path / "tls" / "absent.crt"
    monkeypatch.setattr(cosign_mod, "_CHUTES_TLS_ROOTS", absent)

    env = _cosign_env(CHUTES_IMAGE, _config())

    assert env["SSL_CERT_FILE"] == str(absent)
    assert env["SSL_CERT_DIR"] == str(absent.parent)


@pytest.mark.parametrize(
    "image, signature_repository",
    [
        ("REGISTRY.CHUTES.AI/owner/app:1", None),
        ("registry.chutes.ai:443/owner/app:1", None),
        (CHUTES_IMAGE, "Registry.Chutes.AI:443/signatures"),
    ],
)
def test_chutes_registry_is_recognised_in_any_case_and_with_port_443(
    monkeypatch, roots, image, signature_repository
):
    monkeypatch.setattr(cosign_mod, "_CHUTES_TLS_ROOTS", roots)

    env = _cosign_env(image, _config(signature_repository))

    assert env["SSL_CERT_FILE"] == str(roots)


def test_cosign_env_still_names_the_signature_repository(monkeypatch, roots):
    monkeypatch.setattr(cosign_mod, "_CHUTES_TLS_ROOTS", roots)

    env = _cosign_env(CHUTES_IMAGE, _config("registry.chutes.ai/signatures"))

    assert env["COSIGN_REPOSITORY"] == "registry.chutes.ai/signatures"
    assert env["SIGSTORE_NO_CACHE"] == "1"
