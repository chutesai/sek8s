"""Tests for the published TEE verifier (tools/tee-verify/verify_chute.py).

Only what runs offline: the values the quote must carry, the measurement match, the SEV-SNP
report checks made before AMD's key server is asked, and the key-possession signature.
"""

import base64
import datetime
import hashlib
import struct
import sys
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from cryptography.x509.oid import NameOID

# verify_chute.py is a standalone script, not an installed package.
_TOOL = Path(__file__).resolve().parents[2] / "tools" / "tee-verify"
if str(_TOOL) not in sys.path:
    sys.path.insert(0, str(_TOOL))

import verify_chute  # noqa: E402

NONCE = "ab" * 32
E2E_PUBKEY = "c29tZS1tbC1rZW0ta2V5"


@pytest.fixture(scope="module")
def tls_identity():
    """An RSA key and a self-signed certificate for it, as the attestation proxy has."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "sec-test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA256())
    )
    return key, cert


def _n() -> bytes:
    return hashlib.sha256((NONCE + E2E_PUBKEY).encode()).digest()


def test_without_workload_the_quote_and_gpus_carry_the_nonce_and_key_hash():
    assert verify_chute.expected_values(NONCE, E2E_PUBKEY, {}) == (
        _n().hex(),
        _n().hex(),
    )


def test_with_workload_the_quote_also_binds_the_image_and_evidence():
    entry = {
        "workload": {"image_digest": "sha256:" + "11" * 32},
        "gpu_evidence_raw": '[{"gpu": 0}]',
        "nvswitch_evidence_raw": "[]",
    }
    expected = hashlib.sha256(
        _n()
        + bytes.fromhex("11" * 32)
        + hashlib.sha256(b'[{"gpu": 0}]').digest()
        + hashlib.sha256(b"[]").digest()
    ).hexdigest()

    # The GPU evidence still carries the nonce and key hash alone.
    assert verify_chute.expected_values(NONCE, E2E_PUBKEY, entry) == (
        expected,
        _n().hex(),
    )


def test_the_second_half_of_report_data_is_the_certificate_key_hash(tls_identity):
    _, cert = tls_identity
    entry = {"certificate": base64.b64encode(cert.public_bytes(Encoding.DER)).decode()}
    spki = cert.public_key().public_bytes(
        Encoding.DER, PublicFormat.SubjectPublicKeyInfo
    )

    assert verify_chute.cert_public_key_hash(entry) == hashlib.sha256(spki).hexdigest()


@pytest.mark.parametrize(
    ("version", "expected"),
    [("1.6.0", (1, 6, 0)), ("1.6.0-rc.1", (1, 6, 0)), ("1.10.2", (1, 10, 2))],
)
def test_the_vm_version_ignores_a_suffix(version, expected):
    assert verify_chute.vm_version({"version": version}) == expected


PUBLISHED = [
    {"version": "1.5.0", "gpu_count": 8, "mrtd": "aa", "rtmr0": "bb"},
    {"version": "1.6.0", "gpu_count": 8, "mrtd": "aa", "rtmr0": "cc"},
]


def test_a_measurement_matches_the_entry_with_the_same_values_in_any_case():
    entry = verify_chute.match_measurement(
        PUBLISHED, {"mrtd": "AA", "rtmr0": "CC"}, [{}] * 8
    )
    assert entry["version"] == "1.6.0"


def test_a_measurement_with_fewer_gpus_than_the_entry_is_refused():
    with pytest.raises(ValueError, match="7 GPUs attested, 8 expected"):
        verify_chute.match_measurement(
            PUBLISHED, {"mrtd": "aa", "rtmr0": "cc"}, [{}] * 7
        )


def test_an_unpublished_measurement_is_refused():
    with pytest.raises(ValueError, match="match no published VM image"):
        verify_chute.match_measurement(
            PUBLISHED, {"mrtd": "aa", "rtmr0": "dd"}, [{}] * 8
        )


def test_a_tcb_version_unpacks_into_its_firmware_levels():
    value = struct.unpack("<Q", bytes([3, 0, 0, 0, 0, 0, 27, 86]))[0]
    assert verify_chute._tcb(value) == {
        "bootloader": 3,
        "tee": 0,
        "snp": 27,
        "microcode": 86,
    }


PRODUCT_LINES = [
    {
        "product": "Genoa",
        "variants": [{"cpuid_family": 25, "cpuid_model": 17, "cpuid_stepping": 1}],
    }
]


def _snp_report(**fields) -> bytearray:
    """A report that passes every check made before AMD's key server is asked."""
    values = {"version": 5, "policy": 1 << 17, "vmpl": 0, "sig_algo": 1, "flags": 0}
    values |= fields
    report = bytearray(1184)
    struct.pack_into("<I", report, 0x000, values["version"])
    struct.pack_into("<Q", report, 0x008, values["policy"])
    struct.pack_into("<I", report, 0x030, values["vmpl"])
    struct.pack_into("<I", report, 0x034, values["sig_algo"])
    struct.pack_into("<I", report, 0x048, values["flags"])
    report[0x188:0x18B] = bytes(values.get("cpuid", (25, 17, 1)))
    return report


class _Fetched(Exception):
    pass


def _no_fetch(path):
    raise _Fetched(path)


def test_an_snp_report_that_passes_the_local_checks_goes_on_to_amd():
    with pytest.raises(_Fetched):
        verify_chute.verify_snp_report(
            bytes(_snp_report()), PRODUCT_LINES, fetch=_no_fetch
        )


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"version": 2}, "unsupported report version"),
        ({"sig_algo": 2}, "not ECDSA P-384"),
        ({"vmpl": 1}, "not produced at VMPL 0"),
        ({"policy": (1 << 17) | (1 << 19)}, "allows hypervisor debugging"),
        ({"policy": (1 << 17) | (1 << 18)}, "allows migration"),
        ({"policy": 0}, "reserved bit 17 is clear"),
        ({"flags": 1 << 2}, "not signed by a VCEK"),
        ({"cpuid": (25, 17, 9)}, "not an accepted SEV-SNP variant"),
    ],
)
def test_an_snp_report_is_refused_before_amd_is_asked(fields, reason):
    with pytest.raises(AssertionError, match=reason):
        verify_chute.verify_snp_report(
            bytes(_snp_report(**fields)), PRODUCT_LINES, fetch=_no_fetch
        )


def _signed_entry(tls_identity, body: bytes, signed: bytes) -> dict:
    key, cert = tls_identity
    signature = key.sign(signed, padding.PKCS1v15(), hashes.SHA256())
    return {
        "certificate": base64.b64encode(cert.public_bytes(Encoding.DER)).decode(),
        "signature": base64.b64encode(signature).decode(),
        "attested_body": base64.b64encode(body).decode(),
    }


def test_a_body_signed_by_the_attested_key_proves_possession(tls_identity):
    entry = _signed_entry(tls_identity, b'{"quote": "x"}', b'{"quote": "x"}')
    assert verify_chute.verify_signature(entry) is True


def test_a_body_the_attested_key_did_not_sign_is_refused(tls_identity):
    entry = _signed_entry(tls_identity, b'{"quote": "y"}', b'{"quote": "x"}')
    with pytest.raises(ValueError, match="not signed by the attested TLS private key"):
        verify_chute.verify_signature(entry)


def test_without_signature_fields_possession_is_not_checked():
    assert verify_chute.verify_signature({"certificate": ""}) is False
