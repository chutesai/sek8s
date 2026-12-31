"""Tests for the published TEE verifier (tools/tee-verify/verify_chute.py).

Only what runs offline: the values the quote must carry, the measurement match, the SEV-SNP
report checks made before AMD's key server is asked, the key-possession signature, and the
NRAS token checks against a fake NRAS.
"""

import base64
import datetime
import hashlib
import json
import struct
import sys
import time
from pathlib import Path

import pytest
import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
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


CHUTE_ID = "6f2e9b0c-chute"
CONFIG_ID = "a41d77e2-config"
WORKLOAD = {
    "image_digest": "sha256:" + "11" * 32,
    "chute_id": CHUTE_ID,
    "config_id": CONFIG_ID,
}


def test_with_workload_the_quote_also_binds_the_workload_and_evidence():
    entry = {
        "workload": WORKLOAD,
        "gpu_evidence_raw": '[{"gpu": 0}]',
        "nvswitch_evidence_raw": "[]",
    }
    expected = hashlib.sha256(
        _n()
        + bytes.fromhex("11" * 32)
        + hashlib.sha256(CHUTE_ID.encode()).digest()
        + hashlib.sha256(CONFIG_ID.encode()).digest()
        + hashlib.sha256(b'[{"gpu": 0}]').digest()
        + hashlib.sha256(b"[]").digest()
    ).hexdigest()

    # The GPU evidence still carries the nonce and key hash alone.
    assert verify_chute.expected_values(NONCE, E2E_PUBKEY, entry) == (
        expected,
        _n().hex(),
    )


def test_a_workload_for_the_chute_and_its_listed_launch_config_passes():
    verify_chute.check_workload_ids(WORKLOAD, CHUTE_ID, CONFIG_ID)


@pytest.mark.parametrize(
    ("chute_id", "config_id", "reason"),
    [
        (
            "other-chute",
            CONFIG_ID,
            f"the quote is for chute {CHUTE_ID}, not other-chute",
        ),
        (CHUTE_ID, "other-config", "the API lists other-config"),
        (CHUTE_ID, None, "returned no config_id"),
    ],
    ids=["other-chute", "other-config", "no-listed-config"],
)
def test_a_workload_for_another_chute_or_launch_config_is_refused(
    chute_id, config_id, reason
):
    with pytest.raises(ValueError, match=reason):
        verify_chute.check_workload_ids(WORKLOAD, chute_id, config_id)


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
    entry = verify_chute.match_measurement(PUBLISHED, {"mrtd": "AA", "rtmr0": "CC"})
    assert entry["version"] == "1.6.0"


def test_an_unpublished_measurement_is_refused():
    with pytest.raises(ValueError, match="match no published VM image"):
        verify_chute.match_measurement(PUBLISHED, {"mrtd": "aa", "rtmr0": "dd"})


def test_a_one_gpu_chute_on_an_eight_gpu_host_passes_the_count():
    verify_chute.check_gpu_count([{}], 1, PUBLISHED[1])


def test_evidence_for_fewer_gpus_than_the_chute_uses_is_refused():
    with pytest.raises(ValueError, match="1 GPUs attested, the chute uses 2"):
        verify_chute.check_gpu_count([{}], 2, PUBLISHED[1])


def test_a_chute_with_more_gpus_than_the_host_class_is_refused():
    with pytest.raises(ValueError, match="uses 9 GPUs, the host class has 8"):
        verify_chute.check_gpu_count([{}] * 9, 9, PUBLISHED[1])


@pytest.mark.parametrize(
    ("outcomes", "allow_platform_only", "accepted"),
    [
        ({"a": "image-verified", "b": "image-verified"}, False, True),
        ({}, False, False),
        ({"a": "image-verified", "b": "platform-only"}, False, False),
        ({"a": "image-verified", "b": "platform-only"}, True, True),
        ({"a": "image-verified", "b": "unavailable"}, True, False),
        ({"a": "image-verified", "b": "FAILED"}, True, False),
    ],
)
def test_a_run_passes_only_if_every_covered_instance_is_accepted(
    outcomes, allow_platform_only, accepted
):
    assert verify_chute.all_accepted(outcomes, allow_platform_only) is accepted


# --- NVIDIA attestation (NRAS) ----------------------------------------------------------------

KID = "nv-eat-kid-test"
GPU_NONCE = "cd" * 32
GPUS = [{"evidence": "ZQ==", "certificate": "Yw==", "arch": "HOPPER"}] * 2


@pytest.fixture(scope="module")
def nras_signer():
    """A P-384 key and the JWKS entry NRAS would publish for it."""
    key = ec.generate_private_key(ec.SECP384R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "nras-test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + datetime.timedelta(days=1))
        .sign(key, hashes.SHA384())
    )
    der = base64.b64encode(cert.public_bytes(Encoding.DER)).decode()
    return key, {"keys": [{"kty": "EC", "crv": "P-384", "kid": KID, "x5c": [der]}]}


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _token(key, claims: dict, kid=KID) -> str:
    claims = {"iss": verify_chute.NRAS_URL, "exp": int(time.time()) + 600, **claims}
    signing_input = (
        _b64url(json.dumps({"kid": kid, "alg": "ES384"}).encode())
        + "."
        + _b64url(json.dumps(claims).encode())
    )
    r, s = decode_dss_signature(
        key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA384()))
    )
    return signing_input + "." + _b64url(r.to_bytes(48, "big") + s.to_bytes(48, "big"))


def _nras_reply(key, devices=2, overall=None, device=None, tamper=None) -> list:
    """NRAS's reply: the overall token, then each device's token by name."""
    chains = {chain: verify_chute.VALID_CHAIN for chain in verify_chute.GPU_CERT_CHAINS}
    passed = {"eat_nonce": GPU_NONCE, "measres": "success", **chains}
    tokens = {
        f"GPU-{i}": _token(key, {**passed, **(device or {})}) for i in range(devices)
    }
    submods = {
        name: ["DIGEST", ["SHA-256", hashlib.sha256(token.encode()).hexdigest()]]
        for name, token in tokens.items()
    }
    if tamper:
        tokens["GPU-0"] = tamper(tokens["GPU-0"])
    claims = {
        "eat_nonce": GPU_NONCE,
        "x-nvidia-overall-att-result": True,
        "submods": submods,
        **(overall or {}),
    }
    return [["JWT", _token(key, claims)], tokens]


@pytest.fixture
def nras(monkeypatch, nras_signer):
    """NRAS answering with the reply a test sets; records what it was sent."""
    key, jwks = nras_signer
    state = {"reply": _nras_reply(key), "status": 200, "sent": None}
    monkeypatch.setattr(verify_chute, "_nras_keys", {})

    def post(url, json=None, timeout=None):
        assert timeout == verify_chute.TIMEOUT
        state["sent"] = (url, json)
        return _respond(state["reply"], state["status"])

    monkeypatch.setattr(verify_chute.requests, "post", post)
    monkeypatch.setattr(verify_chute.requests, "get", lambda *a, **k: _respond(jwks))
    return key, state


def test_evidence_nras_attests_for_the_nonce_passes(nras):
    verify_chute.nvidia_attest("gpu", GPUS, GPU_NONCE)


def test_gpu_evidence_is_sent_with_its_architecture_and_switch_evidence_as_ls10(nras):
    _, state = nras
    verify_chute.nvidia_attest("gpu", GPUS, GPU_NONCE)
    url, body = state["sent"]
    assert url.endswith("/v4/attest/gpu") and body["claims_version"] == "4.0"
    assert body["arch"] == "HOPPER" and body["nonce"] == GPU_NONCE
    assert body["evidence_list"] == [{"evidence": "ZQ==", "certificate": "Yw=="}] * 2

    verify_chute.nvidia_attest("switch", [{"evidence": "cw=="}] * 2, GPU_NONCE)
    url, body = state["sent"]
    assert url.endswith("/v3/attest/switch") and body["claims_version"] == "2.0"
    assert body["arch"] == "LS10"


def _other_key_reply(key):
    other = ec.generate_private_key(ec.SECP384R1())
    reply = _nras_reply(key)
    reply[0][1] = _token(
        other, {"eat_nonce": GPU_NONCE, "x-nvidia-overall-att-result": True}
    )
    return reply


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (
            lambda k: _nras_reply(
                k,
                overall={"x-nvidia-overall-att-result": False},
                device={"measres": "fail", "x-nvidia-gpu-arch-check": False},
            ),
            "did not attest.*GPU-0: measres fail, failed \\['x-nvidia-gpu-arch-check'\\]",
        ),
        (lambda k: _nras_reply(k, overall={"eat_nonce": "ef" * 32}), "different nonce"),
        (
            lambda k: _nras_reply(k, device={"eat_nonce": "ef" * 32}),
            "different nonce for GPU-0",
        ),
        (lambda k: _nras_reply(k, devices=1), "1 result\\(s\\) for 2 device\\(s\\)"),
        (
            lambda k: _nras_reply(
                k, tamper=lambda t: _token(k, {"eat_nonce": GPU_NONCE})
            ),
            "not the one its overall token signs",
        ),
        (lambda k: _nras_reply(k, overall={"exp": 1}), "expired"),
        (lambda k: _nras_reply(k, overall={"iss": "https://example.com"}), "issued by"),
        (_other_key_reply, "signature is invalid"),
        (
            lambda k: [["JWT", _token(k, {}, kid="unknown")], {}],
            "no P-384 key 'unknown'",
        ),
        (lambda k: {"detail": "bad"}, "unexpected response"),
    ],
    ids=[
        "not-attested",
        "other-nonce",
        "device-other-nonce",
        "missing-device",
        "swapped-device-token",
        "expired",
        "other-issuer",
        "other-key",
        "unknown-kid",
        "other-shape",
    ],
)
def test_evidence_nras_does_not_attest_for_the_nonce_is_refused(nras, reply, reason):
    key, state = nras
    state["reply"] = reply(key)
    with pytest.raises(ValueError, match=reason):
        verify_chute.nvidia_attest("gpu", GPUS, GPU_NONCE)


@pytest.mark.parametrize("chain", verify_chute.GPU_CERT_CHAINS)
@pytest.mark.parametrize(
    "stated",
    [
        None,
        True,
        {},
        {**verify_chute.VALID_CHAIN, "x-nvidia-cert-status": "expired"},
        {**verify_chute.VALID_CHAIN, "x-nvidia-cert-ocsp-status": "revoked"},
        {**verify_chute.VALID_CHAIN, "x-nvidia-cert-ocsp-response-valid": False},
        {**verify_chute.VALID_CHAIN, "x-nvidia-cert-ocsp-nonce-matches": False},
    ],
    ids=[
        "missing",
        "older-form",
        "empty",
        "expired",
        "revoked",
        "invalid-ocsp-answer",
        "old-ocsp-answer",
    ],
)
def test_a_gpu_without_a_valid_certificate_chain_is_refused(nras, chain, stated):
    """Also when NVIDIA's overall result is true."""
    key, state = nras
    state["reply"] = _nras_reply(key, device={chain: stated})
    reason = rf"GPU-0: measres success, failed \[\], not stated valid \['{chain}'\]"
    with pytest.raises(ValueError, match=reason):
        verify_chute.nvidia_attest("gpu", GPUS, GPU_NONCE)


def test_a_refusal_before_the_chains_are_checked_names_what_failed(nras):
    key, state = nras
    mismatch = "x-nvidia-gpu-attestation-report-nonce-match"
    unchecked = {
        "x-nvidia-cert-status": None,
        "x-nvidia-cert-ocsp-status": None,
        "x-nvidia-cert-ocsp-response-valid": False,
        "x-nvidia-cert-ocsp-nonce-matches": True,
    }
    chains = dict.fromkeys(verify_chute.GPU_CERT_CHAINS, unchecked)
    state["reply"] = _nras_reply(
        key,
        overall={"x-nvidia-overall-att-result": False},
        device={**chains, "measres": None, mismatch: False},
    )
    reason = rf"GPU-0: measres None, failed \['{mismatch}'\], not stated valid \['"
    with pytest.raises(ValueError, match=reason):
        verify_chute.nvidia_attest("gpu", GPUS, GPU_NONCE)


def test_evidence_nras_refuses_is_refused_with_its_answer(nras):
    _, state = nras
    state["reply"], state["status"] = {"detail": "evidence is invalid"}, 400
    with pytest.raises(ValueError, match="HTTP 400 .*evidence is invalid"):
        verify_chute.nvidia_attest("gpu", GPUS, GPU_NONCE)


def test_gpu_evidence_of_mixed_architectures_is_refused(nras):
    mixed = [GPUS[0], {**GPUS[0], "arch": "BLACKWELL"}]
    with pytest.raises(ValueError, match="mixed or missing"):
        verify_chute.nvidia_attest("gpu", mixed, GPU_NONCE)


# --- GPU_INFO in the attestation report -------------------------------------------------------


def _gpu_report(
    fields: list[tuple[int, bytes]], record=b"\x00" * 10, header=None
) -> bytes:
    """An attestation report: the 37-byte request, then the response with these opaque fields. With
    a ``header``, in the layout of newer drivers."""
    if header is None:
        opaque = b"".join(struct.pack("<HH", f, len(v)) + v for f, v in fields)
    else:
        opaque = header + b"".join(
            struct.pack("<HHH", f, 0x82, len(v)) + v for f, v in fields
        )
    response = (
        b"\x11\x60\x00\x00\x01"
        + len(record).to_bytes(3, "little")
        + record
        + b"\x22" * 32
        + struct.pack("<H", len(opaque))
        + opaque
        + b"\x33" * 96
    )
    return b"\x44" * verify_chute.SPDM_REQUEST_LENGTH + response


def _header(profile=0, major=2, minor=0) -> bytes:
    return b"NVDAOD" + struct.pack("<HBBxx", profile, major, minor)


@pytest.mark.parametrize(
    "header",
    [None, _header(), _header(minor=7)],
    ids=["no-header", "header", "later-minor-version"],
)
def test_a_gpus_chip_is_read_from_the_gpu_info_field(header):
    info = struct.pack("<II", 0x1A0, 0x03)
    report = _gpu_report(
        [(3, b"595.91.07"), (verify_chute.OPAQUE_GPU_INFO, info), (6, b"v")],
        header=header,
    )
    evidence = [{"evidence": base64.b64encode(report).decode()}]
    assert verify_chute.gpu_chips(evidence) == [(0x1A0, 0x03)]


@pytest.mark.parametrize(
    ("report", "reason"),
    [
        (_gpu_report([(3, b"595.112.07")], header=_header()), "no GPU_INFO"),
        (_gpu_report([], header=_header(major=3)), "version 3, profile 0"),
        (_gpu_report([], header=_header(profile=1)), "version 2, profile 1"),
        (_gpu_report([], header=b"NVDAOD"), "truncated"),
        (_gpu_report([(3, b"595.91.07")]), "no GPU_INFO"),
        (
            _gpu_report([(verify_chute.OPAQUE_GPU_INFO, struct.pack("<I", 0x180))]),
            "GPU_INFO field is truncated",
        ),
        (_gpu_report([(3, b"x" * 40)])[:-120], "truncated"),
        (b"\x44" * 40, "truncated"),
    ],
    ids=[
        "header-no-gpu-info",
        "other-major-version",
        "other-profile",
        "short-header",
        "no-gpu-info",
        "short-gpu-info",
        "short-opaque",
        "short-report",
    ],
)
def test_a_report_without_a_whole_gpu_info_field_is_refused(report, reason):
    with pytest.raises(ValueError, match=reason):
        verify_chute.gpu_chips([{"evidence": base64.b64encode(report).decode()}])


def test_a_refused_digest_list_request_stops_the_run(monkeypatch):
    response = requests.Response()
    response.status_code = 429
    monkeypatch.setattr(verify_chute.requests, "get", lambda *a, **k: response)

    with pytest.raises(requests.HTTPError):
        verify_chute.PublishedDigests().matches("chute", "v1", "sha256:" + "11" * 32)


OLD = "sha256:" + "aa" * 32
NEW = "sha256:" + "bb" * 32


def _respond(body, status=200):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode()
    return response


def _api(monkeypatch, chute=None):
    """GET /chutes/image_digests with one public chute mid rolling update, and GET /chutes/{id}
    for a private one."""
    calls = []

    def get(url, params=None, headers=None, timeout=None):
        assert timeout == verify_chute.TIMEOUT
        calls.append(url)
        if url.endswith("/chutes/image_digests"):
            items = [
                {
                    "chute_id": "public",
                    "name": "owner/public",
                    "versions": [
                        {"version": "v1", "image_digest": OLD},
                        {"version": "v2", "image_digest": NEW},
                    ],
                }
            ]
            return _respond({"total": 1, "page": 0, "limit": 1000, "items": items})
        return _respond(chute or {}, 200 if chute else 404)

    monkeypatch.setattr(verify_chute.requests, "get", get)
    return calls


def test_an_instance_still_on_the_previous_version_matches_that_versions_digest(
    monkeypatch,
):
    _api(monkeypatch)
    digests = verify_chute.PublishedDigests()

    assert digests.matches("public", "v1", OLD)
    assert digests.matches("public", "v2", NEW)


@pytest.mark.parametrize(
    ("version", "digest"),
    [("v1", NEW), ("v2", OLD), ("v3", NEW)],
    ids=["other-versions-digest", "previous-digest-on-new-version", "unlisted-version"],
)
def test_a_digest_not_published_for_the_instances_version_does_not_match(
    monkeypatch, version, digest
):
    _api(monkeypatch)

    assert not verify_chute.PublishedDigests().matches("public", version, digest)


def test_a_private_chute_matches_its_current_versions_digest(monkeypatch):
    calls = _api(monkeypatch, chute={"version": "p1", "image": {"digest": NEW}})
    digests = verify_chute.PublishedDigests(api_key="key")

    assert digests.matches("private", "p1", NEW)
    assert not digests.matches("private", "p0", NEW)
    assert calls[-1].endswith("/chutes/private")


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
    values = {"version": 5, "policy": 0x30000, "vmpl": 0, "sig_algo": 1, "flags": 0}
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
        ({"policy": 0x30000 | (1 << 19)}, "guest policy 0xb0000 is not 0x30000"),
        ({"policy": 0x30000 | (1 << 18)}, "guest policy 0x70000 is not 0x30000"),
        ({"policy": 0x30000 | (1 << 21)}, "guest policy 0x230000 is not 0x30000"),
        ({"policy": 1 << 17}, "guest policy 0x20000 is not 0x30000"),
        ({"flags": 1 << 2}, "not signed by a VCEK"),
        ({"cpuid": (25, 17, 9)}, "not an accepted SEV-SNP variant"),
    ],
)
def test_an_snp_report_is_refused_before_amd_is_asked(fields, reason):
    with pytest.raises(AssertionError, match=reason):
        verify_chute.verify_snp_report(
            bytes(_snp_report(**fields)), PRODUCT_LINES, fetch=_no_fetch
        )


def _body(quote="cTE=", nonce=NONCE) -> bytes:
    """The chute's evidence response, as the proxy signs it."""
    return json.dumps({"evidence": {"quote": quote}, "nonce": nonce}).encode()


def _signed_entry(tls_identity, body: bytes, signed: bytes, quote="cTE=") -> dict:
    key, cert = tls_identity
    signature = key.sign(signed, padding.PKCS1v15(), hashes.SHA256())
    return {
        "quote": quote,
        "certificate": base64.b64encode(cert.public_bytes(Encoding.DER)).decode(),
        "signature": base64.b64encode(signature).decode(),
        "attested_body": base64.b64encode(body).decode(),
    }


def test_a_body_signed_by_the_attested_key_proves_possession(tls_identity):
    entry = _signed_entry(tls_identity, _body(), _body())
    assert verify_chute.verify_signature(entry, NONCE) is True


def test_a_body_the_attested_key_did_not_sign_is_refused(tls_identity):
    entry = _signed_entry(tls_identity, _body("cTI="), _body())
    with pytest.raises(ValueError, match="not signed by the attested TLS private key"):
        verify_chute.verify_signature(entry, NONCE)


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (_body(quote="cTI="), "different quote"),
        (_body(nonce="cd" * 32), "different nonce"),
        (b'{"quote": "cTE="}', "not an evidence response"),
        (b"not json", "not an evidence response"),
    ],
    ids=["other-quote", "other-nonce", "other-shape", "not-json"],
)
def test_a_signed_body_not_carrying_the_verified_quote_and_nonce_is_refused(
    tls_identity, body, reason
):
    """A valid signature over another response proves nothing about this quote."""
    entry = _signed_entry(tls_identity, body, body)
    with pytest.raises(ValueError, match=reason):
        verify_chute.verify_signature(entry, NONCE)


def _legacy_body(quote="cTE=", nonce=NONCE) -> bytes:
    """The evidence response as proxies in VM images before 1.5.0 sign it."""
    return json.dumps({"evidence": {"tdx_quote": quote}, "nonce": nonce}).encode()


def test_a_legacy_body_carrying_the_verified_quote_proves_possession(tls_identity):
    entry = _signed_entry(tls_identity, _legacy_body(), _legacy_body())
    assert verify_chute.verify_signature(entry, NONCE) is True


def test_a_legacy_body_carrying_another_quote_is_refused(tls_identity):
    body = _legacy_body(quote="cTI=")
    entry = _signed_entry(tls_identity, body, body)
    with pytest.raises(ValueError, match="different quote"):
        verify_chute.verify_signature(entry, NONCE)


def test_without_signature_fields_possession_is_not_checked():
    assert verify_chute.verify_signature({"certificate": ""}, NONCE) is False


# --- SEV-SNP requirements ---------------------------------------------------------------------

LINE = {"platform_info_bits": [], "mitigation_vector_bits": []}
VARIANT = {"min_tcb": {"bootloader": 9, "tee": 0, "snp": 23, "microcode": 72}}
GOOD_TCB = bytes([9, 0, 0, 0, 0, 0, 23, 72])
OLD_TCB = bytes([9, 0, 0, 0, 0, 0, 23, 71])


def _report_with_tcbs(**tcbs) -> bytes:
    report = _snp_report()
    for name, offset in verify_chute.TCB_OFFSETS.items():
        struct.pack_into("8s", report, offset, tcbs.get(name, GOOD_TCB))
    return bytes(report)


def test_a_report_whose_every_tcb_meets_the_minimum_passes():
    verify_chute.check_snp_requirements(_report_with_tcbs(), LINE, VARIANT)


@pytest.mark.parametrize("name", ["reported", "committed", "launch"])
def test_any_tcb_below_the_minimum_is_refused(name):
    """Microcode loaded after launch raises the reported TCB alone."""
    with pytest.raises(AssertionError, match=f"{name} TCB"):
        verify_chute.check_snp_requirements(
            _report_with_tcbs(**{name: OLD_TCB}), LINE, VARIANT
        )


# --- GPU models -------------------------------------------------------------------------------

GH100, GB110 = (0x180, 0x00), (0x1A0, 0x03)


def test_gpus_of_the_host_class_model_pass():
    verify_chute.check_gpu_models([GH100, GH100], {"expected_gpus": ["h200"]})


def test_a_gpu_of_another_model_is_refused():
    with pytest.raises(ValueError, match="are not h200"):
        verify_chute.check_gpu_models([GH100, GB110], {"expected_gpus": ["h200"]})


def test_a_host_class_naming_an_unknown_model_is_refused():
    with pytest.raises(ValueError, match="unknown GPU model"):
        verify_chute.check_gpu_models([GH100], {"expected_gpus": ["h100"]})


def test_a_digest_list_page_limit_below_one_stops_the_run(monkeypatch):
    """The page count would never reach the total."""
    response = _respond({"total": 5, "page": 0, "limit": 0, "items": []})
    monkeypatch.setattr(verify_chute.requests, "get", lambda *a, **k: response)

    with pytest.raises(ValueError, match="page limit 0"):
        verify_chute.PublishedDigests().matches("chute", "v1", OLD)
