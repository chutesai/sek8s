"""The Chutes TLS root certificates: what the role's source directory may hold.

The role joins every file in the directory into the trust store that connections to Chutes
hosts use, so every file is a trust anchor. Each holds one self-signed CA certificate: a
server or intermediate certificate here would stop matching at its next renewal.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.x509.oid import ExtensionOID

REPO = Path(__file__).resolve().parents[2]
ROOTS_DIR = REPO / "ansible/guest/roles/chutes-tls-roots/files/roots"


def _files():
    return sorted(ROOTS_DIR.iterdir())


def _roots():
    return [x509.load_pem_x509_certificate(f.read_bytes()) for f in _files()]


def test_every_file_is_one_pem_certificate():
    assert _files()
    for path in _files():
        assert path.suffix == ".crt", path.name
        certs = x509.load_pem_x509_certificates(path.read_bytes())
        assert len(certs) == 1, path.name
        assert path.read_bytes().endswith(b"-----END CERTIFICATE-----\n"), path.name


def test_no_certificate_appears_twice():
    roots = _roots()

    assert len({cert.fingerprint(hashes.SHA256()) for cert in roots}) == len(roots)


def test_every_certificate_is_a_self_signed_ca():
    for cert in _roots():
        assert cert.subject == cert.issuer, cert.subject.rfc4514_string()
        cert.verify_directly_issued_by(cert)
        constraints = cert.extensions.get_extension_for_oid(
            ExtensionOID.BASIC_CONSTRAINTS
        )
        assert constraints.value.ca is True, cert.subject.rfc4514_string()


def test_no_certificate_is_within_a_year_of_expiry():
    soon = datetime.now(timezone.utc) + timedelta(days=365)

    for cert in _roots():
        assert cert.not_valid_after_utc > soon, cert.subject.rfc4514_string()
