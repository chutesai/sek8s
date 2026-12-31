"""Verify the TEE attestation of the running instances of a Chutes chute.

For each instance: the Intel TDX quote or AMD SEV-SNP report and its binding to a fresh nonce,
the measurements against the published VM images, the workload (image digest, chute and launch
config), the NVIDIA GPU and NVSwitch evidence, and the responder's key. See
docs/tee-verification.md for what each check proves.

The API returns E2E keys for at most five instances per request, chosen at random, so a run
covers those instances only. It exits 0 only if every one of them is image-verified; pass
--allow-platform-only to also accept instances on a VM image before 1.6.0, which binds no workload.

    pip install -r requirements.txt
    python verify_chute.py --chute-id <chute-id>   # API key from --api-key or CHUTES_API_KEY
"""

import argparse
import asyncio
import base64
import hashlib
import json
import os
import secrets
import struct
import sys
import time
from datetime import datetime, timezone

import requests
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

API_BASE = "https://api.chutes.ai"
# Seconds to wait on any one HTTP request.
TIMEOUT = 30
# The API collects the evidence of a whole chute for up to 120 seconds.
EVIDENCE_TIMEOUT = 130


# --- AMD SEV-SNP report verification (Step 4b) ---

KDS_URL = "https://kdsintf.amd.com/vcek/v1"
AMD_OID = "1.3.6.1.4.1.3704.1"


def kds_get(path: str) -> bytes:
    response = requests.get(f"{KDS_URL}/{path}", timeout=TIMEOUT)
    response.raise_for_status()
    return response.content


def _tcb(value: int) -> dict:
    """Unpack a Milan/Genoa TCB_VERSION."""
    raw = struct.pack("<Q", value)
    return {"bootloader": raw[0], "tee": raw[1], "snp": raw[6], "microcode": raw[7]}


def _signed_by(
    signature: bytes, data: bytes, hash_alg, issuer: x509.Certificate
) -> None:
    """AMD's ARK and ASK sign with RSA-PSS. Raises InvalidSignature on failure."""
    pss = padding.PSS(mgf=padding.MGF1(hash_alg), salt_length=padding.PSS.DIGEST_LENGTH)
    issuer.public_key().verify(signature, data, pss, hash_alg)


# The guest policy Chutes launches SEV-SNP guests with, required exactly: SMT allowed (bit 16) and
# the must-be-set reserved bit 17; debugging, migration and every other option off. The host sets
# the policy and it is not part of the launch measurement, so the report is where it is checked.
REQUIRED_POLICY = 0x30000

# Report offsets of the TCB the chip reports now, the one it has committed to, and the one the
# guest was launched on.
TCB_OFFSETS = {"reported": 0x180, "committed": 0x1E0, "launch": 0x1F0}


def _extension(cert: x509.Certificate, oid: str) -> bytes:
    return cert.extensions.get_extension_for_oid(x509.ObjectIdentifier(oid)).value.value


def verify_snp_report(report: bytes, product_lines: list, fetch=kds_get) -> dict:
    """Verify an SEV-SNP attestation report against AMD's key chain and the requirements
    Chutes publishes at GET /servers/snp/product_lines. Returns the fields to check next.
    """
    u32 = lambda off: struct.unpack_from("<I", report, off)[0]  # noqa: E731
    u64 = lambda off: struct.unpack_from("<Q", report, off)[0]  # noqa: E731

    version = u32(0x000)
    assert version in (3, 5), f"unsupported report version {version}"
    assert u32(0x034) == 1, "signature algorithm is not ECDSA P-384 / SHA-384"
    assert u32(0x030) == 0, "report was not produced at VMPL 0"

    policy = u64(0x008)
    assert (
        policy == REQUIRED_POLICY
    ), f"guest policy {policy:#x} is not {REQUIRED_POLICY:#x}"
    # FLAGS bits 4:2 name the signing key; it must be the chip's own VCEK (0), not a VLEK.
    assert (u32(0x048) >> 2) & 0b111 == 0, "report is not signed by a VCEK"

    # Which accepted product line and CPU variant produced it, from its CPUID fields.
    cpuid = (report[0x188], report[0x189], report[0x18A])
    matches = [
        (line, variant)
        for line in product_lines
        for variant in line["variants"]
        if (variant["cpuid_family"], variant["cpuid_model"], variant["cpuid_stepping"])
        == cpuid
    ]
    assert matches, f"CPU {cpuid} is not an accepted SEV-SNP variant"
    line, variant = matches[0]
    product = line["product"]

    # Fetch the chip's VCEK at the TCB the report claims, and the product line's chain and CRL.
    tcb = _tcb(u64(0x180))
    chip_id = report[0x1A0:0x1E0]
    vcek = x509.load_der_x509_certificate(
        fetch(
            f"{product}/{chip_id.hex()}?blSPL={tcb['bootloader']}&teeSPL={tcb['tee']}"
            f"&snpSPL={tcb['snp']}&ucodeSPL={tcb['microcode']}"
        )
    )
    ask, ark = x509.load_pem_x509_certificates(fetch(f"{product}/cert_chain"))
    crl = x509.load_der_x509_crl(fetch(f"{product}/crl"))

    # The chain: ARK pinned (never trust a root because KDS served it), ASK signed by it,
    # VCEK signed by the ASK, all currently valid.
    fingerprint = ark.fingerprint(hashes.SHA256()).hex().upper()
    assert (
        fingerprint == line["ark_fingerprint"].upper()
    ), "ARK does not match the pinned key"
    for child, issuer in ((ark, ark), (ask, ark), (vcek, ask)):
        _signed_by(
            child.signature,
            child.tbs_certificate_bytes,
            child.signature_hash_algorithm,
            issuer,
        )
    now = datetime.now(timezone.utc)
    for cert in (ark, ask, vcek):
        assert (
            cert.not_valid_before_utc <= now <= cert.not_valid_after_utc
        ), "certificate expired"

    # Revocation: the CRL must come from the ARK and be current, and must not list the ASK.
    assert crl.issuer == ark.subject, "CRL is not issued by the ARK"
    _signed_by(crl.signature, crl.tbs_certlist_bytes, crl.signature_hash_algorithm, ark)
    assert (
        crl.next_update_utc and crl.last_update_utc <= now <= crl.next_update_utc
    ), "CRL stale"
    assert (
        crl.get_revoked_certificate_by_serial_number(ask.serial_number) is None
    ), "ASK revoked"

    # The VCEK must be this chip's, at this TCB.
    hw_id = _extension(vcek, f"{AMD_OID}.4")
    hw_id = (
        hw_id[2:] if hw_id[:2] == b"\x04\x40" else hw_id
    )  # may be OCTET STRING-wrapped
    assert hw_id == chip_id, "VCEK is for another chip"
    for name, oid in (
        ("bootloader", "3.1"),
        ("tee", "3.2"),
        ("snp", "3.3"),
        ("microcode", "3.8"),
    ):
        spl = _extension(vcek, f"{AMD_OID}.{oid}")  # a DER INTEGER
        assert int.from_bytes(spl[2:], "big") == tcb[name], f"VCEK {name} SPL differs"

    # The report's own signature: ECDSA P-384 over bytes 0x000-0x29F, with r and s stored as
    # 72-byte little-endian fields.
    r = int.from_bytes(report[0x2A0:0x2D0], "little")
    s = int.from_bytes(report[0x2E8:0x318], "little")
    vcek.public_key().verify(
        encode_dss_signature(r, s), report[:0x2A0], ec.ECDSA(hashes.SHA384())
    )

    check_snp_requirements(report, line, variant)

    return {
        "product": product,
        "variant": variant["variant"],
        "measurement": report[0x090:0x0C0].hex().upper(),
        "report_data": report[0x050:0x090].hex().lower(),
    }


def check_snp_requirements(report: bytes, line: dict, variant: dict) -> None:
    """Chutes' requirements for the report's variant: every TCB the report carries meets the
    minimum (microcode can be loaded after launch, so the reported TCB alone is not enough), and
    the bits proving mitigations active are set."""
    u64 = lambda off: struct.unpack_from("<Q", report, off)[0]  # noqa: E731
    minimum = variant["min_tcb"]
    for name, offset in TCB_OFFSETS.items():
        tcb = _tcb(u64(offset))
        assert all(
            tcb[k] >= minimum[k] for k in minimum
        ), f"{name} TCB {tcb} below minimum {minimum}"
    platform_info = u64(0x040)
    for bit in line["platform_info_bits"]:
        assert platform_info >> bit & 1, f"PLATFORM_INFO bit {bit} not set"
    if line["mitigation_vector_bits"]:
        version = struct.unpack_from("<I", report, 0x000)[0]
        assert version >= 5, "report carries no mitigation vector (version 5 required)"
        for name, offset in (("launch", 0x1F8), ("current", 0x200)):
            for bit in line["mitigation_vector_bits"]:
                assert (
                    u64(offset) >> bit & 1
                ), f"{name} mitigation vector bit {bit} not set"


# --- Intel TDX, measurements, GPUs and key possession ---


def verify_tdx_quote(quote_bytes: bytes) -> dict:
    """Verify a TDX quote; return its verified registers and report_data."""
    from dcap_qvl import INTEL_PCS_URL, get_collateral_and_verify

    # Collateral fetched straight from Intel -- dcap-qvl otherwise defaults to a third-party
    # PCCS mirror
    verified_report = asyncio.run(get_collateral_and_verify(quote_bytes, INTEL_PCS_URL))
    report = json.loads(verified_report.to_json())

    status = report.get("status", "Unknown")
    if status != "UpToDate":
        raise ValueError(f"TDX quote verification status: {status}")
    if report.get("advisory_ids"):
        raise ValueError(f"Intel advisories apply: {report['advisory_ids']}")

    td_report = report["report"].get("TD10") or report["report"]["TD15"]["base"]
    # td_attributes is hex-encoded in little-endian (memory) byte order
    if (
        int.from_bytes(bytes.fromhex(td_report["td_attributes"]), byteorder="little")
        & 1
    ):
        raise ValueError("TD is running in debug mode")

    return {
        "measurements": {
            "mrtd": td_report["mr_td"],
            "rtmr0": td_report["rt_mr0"],
            "rtmr1": td_report["rt_mr1"],
            "rtmr2": td_report["rt_mr2"],
            "rtmr3": td_report["rt_mr3"],
        },
        "report_data": td_report["report_data"].lower(),
    }


def verify_quote(tee_type: str, quote_b64: str, product_lines: list) -> dict:
    """Verify either platform's quote; return its verified measurements and report_data."""
    quote_bytes = base64.b64decode(quote_b64)
    if tee_type == "tdx":
        return verify_tdx_quote(quote_bytes)
    if tee_type == "snp":
        snp = verify_snp_report(quote_bytes, product_lines)
        return {
            "measurements": {"measurement": snp["measurement"]},
            "report_data": snp["report_data"],
        }
    raise ValueError(f"unknown tee_type {tee_type!r}")


def match_measurement(published: list, observed: dict) -> dict:
    """The published measurement the verified values match."""
    for entry in published:
        if all(
            entry[field].upper() == value.upper() for field, value in observed.items()
        ):
            return entry
    raise ValueError("measurements match no published VM image")


def check_gpu_count(gpu_evidence: list, chute_gpus: int, entry: dict) -> None:
    """An instance's evidence covers the GPUs its container holds: the chute's GPU count, which
    can be no more than the host class has (the published measurement's gpu_count)."""
    if len(gpu_evidence) != chute_gpus:
        raise ValueError(
            f"{len(gpu_evidence)} GPUs attested, the chute uses {chute_gpus}"
        )
    if chute_gpus > entry["gpu_count"]:
        raise ValueError(
            f"the chute uses {chute_gpus} GPUs, the host class has {entry['gpu_count']}"
        )


# Each GPU model a published VM image can name in expected_gpus, by the chip its signed
# attestation report names: (architecture, implementation), the IDs NVIDIA publishes in
# open-gpu-kernel-modules (src/common/inc/swref/published/nv_arch.h). Models sharing a chip (H100
# and H200 are both GH100) are told apart by the measurements instead.
GPU_CHIPS = {
    "h200": (0x180, 0x00),  # GH100
    "b200": (0x1A0, 0x00),  # GB100
    "b300": (0x1A0, 0x03),  # GB110
    "pro_6000": (0x1B0, 0x02),  # GB202
}


# A GPU attestation report is the SPDM GET_MEASUREMENTS request (37 bytes) and its response:
# a 5-byte header, the measurement record (its 3-byte little-endian length first), a 32-byte
# nonce, then opaque data (its 2-byte length first) of [type: u16][size: u16][value] fields.
# With newer NVIDIA drivers, such as 595.112, the opaque data starts with a 12-byte header:
# "NVDAOD", a u16 profile and the version, major first. Its fields are then
# [type: u16][value type: u16][size: u16][value]:
# https://docs.nvidia.com/attestation/specs/latest/opaque-data-format.html
SPDM_REQUEST_LENGTH = 37
OPAQUE_GPU_INFO = 4
OPAQUE_MAGIC = b"NVDAOD"
OPAQUE_HEADER_LENGTH = 12
OPAQUE_MAJOR = 2


def gpu_info(report: bytes) -> bytes:
    """The GPU_INFO field of an attestation report's opaque data."""
    response = report[SPDM_REQUEST_LENGTH:]
    try:
        record_length = int.from_bytes(response[5:8], "little")
        length_at = 8 + record_length + 32
        (opaque_length,) = struct.unpack_from("<H", response, length_at)
    except struct.error:
        raise ValueError("the GPU attestation report is truncated")
    start = length_at + 2
    opaque = response[start:][:opaque_length]
    if len(opaque) != opaque_length:
        raise ValueError("the GPU attestation report is truncated")
    at, field_header = 0, struct.Struct("<HH")
    if opaque.startswith(OPAQUE_MAGIC):
        at, field_header = OPAQUE_HEADER_LENGTH, struct.Struct("<HxxH")
        if len(opaque) < at:
            raise ValueError("the GPU attestation report is truncated")
        profile, major = struct.unpack_from("<HB", opaque, len(OPAQUE_MAGIC))
        if (profile, major) != (0, OPAQUE_MAJOR):
            raise ValueError(
                f"the GPU attestation report's opaque data has version {major}, profile "
                f"{profile}, which this script does not read"
            )
    while at + field_header.size <= len(opaque):
        field, size = field_header.unpack_from(opaque, at)
        begin = at + field_header.size
        if field == OPAQUE_GPU_INFO:
            return opaque[begin:][:size]
        at = begin + size
    raise ValueError("the GPU attestation report has no GPU_INFO field")


def gpu_chips(gpu_evidence: list) -> list[tuple[int, int]]:
    """Each GPU's chip as (architecture, implementation), from the GPU_INFO field of its
    attestation report. Trust it only after NVIDIA attestation of the same evidence passed: that
    is what checks the report's signature.
    """
    chips = []
    for gpu in gpu_evidence:
        info = gpu_info(base64.b64decode(gpu["evidence"]))
        if len(info) < 8:
            raise ValueError("the GPU_INFO field is truncated")
        chips.append(
            (int.from_bytes(info[0:4], "little"), int.from_bytes(info[4:8], "little"))
        )
    return chips


def check_gpu_models(chips: list[tuple[int, int]], entry: dict) -> None:
    """Every attested GPU is a model the published VM image's host class has."""
    expected = {GPU_CHIPS.get(model) for model in entry["expected_gpus"]}
    if None in expected:
        raise ValueError(f"unknown GPU model in {entry['expected_gpus']}")
    other = sorted({tuple(chip) for chip in chips} - expected)
    if other:
        raise ValueError(
            f"GPU chips {[tuple(map(hex, chip)) for chip in other]} are not "
            f"{', '.join(entry['expected_gpus'])}"
        )


def expected_values(nonce: str, e2e_pubkey: str, entry: dict) -> tuple[str, str]:
    """What the quote's report_data and the GPU evidence must carry for an evidence entry."""
    n = hashlib.sha256((nonce + e2e_pubkey).encode()).hexdigest().lower()
    workload = entry.get("workload")
    if not workload:
        return n, n
    digest = bytes.fromhex(workload["image_digest"].removeprefix("sha256:"))
    chute = hashlib.sha256(workload["chute_id"].encode()).digest()
    config = hashlib.sha256(workload["config_id"].encode()).digest()
    gpu = hashlib.sha256(entry["gpu_evidence_raw"].encode()).digest()
    switch = hashlib.sha256(entry["nvswitch_evidence_raw"].encode()).digest()
    bound = bytes.fromhex(n) + digest + chute + config + gpu + switch
    return hashlib.sha256(bound).hexdigest(), n


def check_workload_ids(workload: dict, chute_id: str, config_id: str | None) -> None:
    """The quote was issued to a pod of the chute you asked about, started with the launch config
    the API lists for this instance."""
    if workload["chute_id"] != chute_id:
        raise ValueError(
            f"the quote is for chute {workload['chute_id']}, not {chute_id}"
        )
    if not config_id:
        raise ValueError("GET /e2e/instances returned no config_id for this instance")
    if workload["config_id"] != config_id:
        raise ValueError(
            f"the quote is for launch config {workload['config_id']}, "
            f"the API lists {config_id}"
        )


def cert_public_key_hash(entry: dict) -> str:
    """What the second half of report_data must be: SHA256 of the certificate's public key."""
    cert = x509.load_der_x509_certificate(base64.b64decode(entry["certificate"]))
    public_key = cert.public_key().public_bytes(
        Encoding.DER, PublicFormat.SubjectPublicKeyInfo
    )
    return hashlib.sha256(public_key).hexdigest()


def vm_version(entry: dict) -> tuple[int, ...]:
    """The X.Y.Z of a published measurement's VM image version, ignoring any suffix."""
    return tuple(int(part) for part in entry["version"].split("-")[0].split(".")[:3])


# The API caches the digest list for a minute, so refetching it sooner gains nothing.
DIGEST_REFRESH_SECONDS = 60


class PublishedDigests:
    """The image digest Chutes publishes for each version of each chute, fetched once and reused
    for every chute and instance you verify. Refetched only on a mismatch, at most once a minute:
    a chute whose image was just updated may not be in the copy you hold yet."""

    def __init__(self, api_key: str | None = None):
        self.api_key = api_key
        # chute ID -> version -> digest: GET /chutes/image_digests
        self.public: dict[str, dict[str, str]] = {}
        # private chutes, which that list leaves out
        self.private: dict[str, dict[str, str]] = {}
        self.fetched_at: float | None = None

    def _fetch(self, chute_id: str) -> None:
        public, page = {}, 0
        while True:
            response = requests.get(
                f"{API_BASE}/chutes/image_digests",
                params={"page": page},
                timeout=TIMEOUT,
            )
            response.raise_for_status()
            body = response.json()
            if body["limit"] < 1:
                raise ValueError(f"digest list page limit {body['limit']}")
            for item in body["items"]:
                public[item["chute_id"]] = {
                    v["version"]: v["image_digest"] for v in item["versions"]
                }
            page += 1
            if page * body["limit"] >= body["total"]:
                break
        self.public = public
        if chute_id not in public and self.api_key:
            # A private chute you can access carries its current version's digest as
            # image.digest on the chute
            response = requests.get(
                f"{API_BASE}/chutes/{chute_id}",
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=TIMEOUT,
            )
            chute = response.json() if response.ok else {}
            digest = (chute.get("image") or {}).get("digest")
            if digest and chute.get("version"):
                self.private[chute_id] = {chute["version"]: digest}
        self.fetched_at = time.monotonic()

    def get(self, chute_id: str, version: str) -> str | None:
        versions = self.public.get(chute_id) or self.private.get(chute_id) or {}
        return versions.get(version)

    def matches(self, chute_id: str, version: str, digest: str) -> bool:
        """Whether digest is the one published for this version of the chute."""
        stale = (
            self.fetched_at is None
            or time.monotonic() - self.fetched_at >= DIGEST_REFRESH_SECONDS
        )
        if self.get(chute_id, version) != digest and stale:
            self._fetch(chute_id)
        return self.get(chute_id, version) == digest


NRAS_URL = "https://nras.attestation.nvidia.com"
# NRAS signing keys by key ID, from its published JWKS.
_nras_keys: dict = {}


def _b64url(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def nras_key(kid: str) -> ec.EllipticCurvePublicKey:
    """The NRAS signing key with this ID. NRAS rotates its keys, so an unknown ID refetches."""
    if kid not in _nras_keys:
        response = requests.get(f"{NRAS_URL}/.well-known/jwks.json", timeout=TIMEOUT)
        response.raise_for_status()
        for key in response.json()["keys"]:
            if key.get("x5c"):
                cert = x509.load_der_x509_certificate(base64.b64decode(key["x5c"][0]))
                _nras_keys[key["kid"]] = cert.public_key()
    key = _nras_keys.get(kid)
    if not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != "secp384r1":
        raise ValueError(f"NRAS publishes no P-384 key {kid!r}")
    return key


def nras_claims(token: str) -> dict:
    """The claims of an NRAS token, once its ES384 signature verifies with NVIDIA's published key
    and it has not expired."""
    try:
        header_b64, payload_b64, signature_b64 = token.split(".")
        header = json.loads(_b64url(header_b64))
        claims = json.loads(_b64url(payload_b64))
        signature = _b64url(signature_b64)
    except (ValueError, TypeError, AttributeError) as e:
        raise ValueError(f"NRAS returned a malformed token ({e!r})")
    if header.get("alg") != "ES384" or len(signature) != 96:
        raise ValueError("NRAS token is not signed with ES384")
    key = nras_key(header.get("kid"))
    der = encode_dss_signature(
        int.from_bytes(signature[:48], "big"), int.from_bytes(signature[48:], "big")
    )
    try:
        key.verify(
            der, f"{header_b64}.{payload_b64}".encode(), ec.ECDSA(hashes.SHA384())
        )
    except InvalidSignature:
        raise ValueError("NRAS token signature is invalid")
    if claims.get("iss") != NRAS_URL:
        raise ValueError(f"NRAS token was issued by {claims.get('iss')!r}")
    if not isinstance(claims.get("exp"), (int, float)) or claims["exp"] <= time.time():
        raise ValueError("NRAS token has expired")
    return claims


# The NRAS endpoint and claims version for each kind of device. Claims version 4.0 judges the GPU
# reports of every driver, older versions refuse those with an "NVDAOD" header.
NRAS_REQUESTS = {"gpu": ("v4/attest/gpu", "4.0"), "switch": ("v3/attest/switch", "2.0")}
# The certificate chains a GPU's claims describe in version 4.0, and what each has to say.
# x-nvidia-cert-status covers the dates only: a revoked certificate shows in the OCSP members.
GPU_CERT_CHAINS = (
    "x-nvidia-gpu-attestation-report-cert-chain",
    "x-nvidia-gpu-driver-rim-cert-chain",
    "x-nvidia-gpu-vbios-rim-cert-chain",
)
VALID_CHAIN = {
    "x-nvidia-cert-status": "valid",
    "x-nvidia-cert-ocsp-status": "good",
    "x-nvidia-cert-ocsp-response-valid": True,
    "x-nvidia-cert-ocsp-nonce-matches": True,
}


def invalid_chains(claims: dict) -> list[str]:
    """The certificate chains that a GPU's claims do not state to be valid and unrevoked."""
    return [
        name
        for name in GPU_CERT_CHAINS
        if not isinstance(claims.get(name), dict)
        or any(claims[name].get(k) != value for k, value in VALID_CHAIN.items())
    ]


def nvidia_attest(device: str, evidence: list, expected_gpu_nonce: str) -> None:
    """Have NVIDIA's Remote Attestation Service (NRAS) verify GPU (``"gpu"``) or NVSwitch
    (``"switch"``) evidence. Raises ValueError unless NRAS attests every device, for this nonce.

    NRAS returns an overall token, signed, whose ``submods`` holds the SHA-256 of each device's
    own token. Both carry the nonce the evidence was requested with.
    """
    if device == "gpu":
        archs = {gpu.get("arch") for gpu in evidence}
        if len(archs) != 1 or None in archs:
            raise ValueError(f"GPU evidence has mixed or missing architectures {archs}")
        arch = archs.pop()
        evidence_list = [
            {"evidence": gpu["evidence"], "certificate": gpu["certificate"]}
            for gpu in evidence
        ]
    else:
        arch, evidence_list = "LS10", evidence
    path, claims_version = NRAS_REQUESTS[device]
    response = requests.post(
        f"{NRAS_URL}/{path}",
        json={
            "nonce": expected_gpu_nonce,
            "evidence_list": evidence_list,
            "arch": arch,
            "claims_version": claims_version,
        },
        timeout=TIMEOUT,
    )
    if response.status_code != 200:
        raise ValueError(
            f"NRAS refused the {device} evidence: HTTP {response.status_code} "
            f"{response.text[:300]}"
        )
    try:
        (kind, overall_token), device_tokens = response.json()
        if kind != "JWT" or not isinstance(device_tokens, dict):
            raise ValueError(kind)
    except (ValueError, TypeError) as e:
        raise ValueError(f"NRAS returned an unexpected response ({e!r})")

    overall = nras_claims(overall_token)
    if overall.get("eat_nonce") != expected_gpu_nonce:
        raise ValueError("NRAS attested a different nonce")
    submods = overall.get("submods") or {}
    if set(submods) != set(device_tokens) or len(device_tokens) != len(evidence):
        raise ValueError(
            f"NRAS returned {len(device_tokens)} result(s) for {len(evidence)} device(s)"
        )
    attested = overall.get("x-nvidia-overall-att-result") is True
    failures = []
    for name, token in device_tokens.items():
        digest = hashlib.sha256(token.encode()).hexdigest()
        if submods[name] != ["DIGEST", ["SHA-256", digest]]:
            raise ValueError(
                f"NRAS result for {name} is not the one its overall token signs"
            )
        claims = nras_claims(token)
        if claims.get("eat_nonce") != expected_gpu_nonce:
            raise ValueError(f"NRAS attested a different nonce for {name}")
        failed = sorted(claim for claim, value in claims.items() if value is False)
        reason = f"{name}: measres {claims.get('measres')}, failed {failed}"
        chains = invalid_chains(claims) if device == "gpu" else []
        if chains:
            attested = False
            # Not "failed": a chain that NRAS didn't get to check has the status null.
            reason += f", not stated valid {chains}"
        if claims.get("measres") != "success" or failed or chains:
            failures.append(reason)
    if not attested:
        raise ValueError(
            "NVIDIA did not attest the evidence: "
            + ("; ".join(failures) or "no detail")
        )


def verify_signature(instance_evidence: dict, nonce: str) -> bool:
    """Verify the X-Signature key-possession proof (attestation proxy >= 0.2.0): the attested key
    signed the response body, and that body carries the quote verified and your nonce.

    Returns True if verified, False if signature fields are absent (older proxy).
    Raises ValueError on a verification failure.
    """
    signature = instance_evidence.get("signature")
    attested_body = instance_evidence.get("attested_body")
    if not signature or not attested_body:
        return False

    cert = x509.load_der_x509_certificate(
        base64.b64decode(instance_evidence["certificate"])
    )
    pub_key = cert.public_key()
    if not isinstance(pub_key, rsa.RSAPublicKey):
        raise ValueError("the attested certificate does not carry an RSA key")
    sig_bytes = base64.b64decode(signature)
    body_bytes = base64.b64decode(attested_body)
    try:
        pub_key.verify(sig_bytes, body_bytes, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature:
        raise ValueError(
            "X-Signature verification failed: response was not signed by the attested TLS private key"
        )
    try:
        body = json.loads(body_bytes)
        signed = body["evidence"]
        # VM images before 1.5.0 sign the quote as "tdx_quote".
        signed_quote = base64.b64decode(
            signed["quote"] if "quote" in signed else signed["tdx_quote"]
        )
        signed_nonce = body["nonce"]
    except (ValueError, TypeError, KeyError) as e:
        raise ValueError(f"the signed body is not an evidence response ({e!r})")
    if signed_quote != base64.b64decode(instance_evidence["quote"]):
        raise ValueError("the signed body carries a different quote")
    if signed_nonce != nonce:
        raise ValueError("the signed body carries a different nonce")
    return True


# The outcome for each instance a run covers.
IMAGE_VERIFIED = "image-verified"  # every check passed, including the bound workload
PLATFORM_ONLY = (
    "platform-only"  # VM image before 1.6.0: every check passed, no workload bound
)
FAILED = "FAILED"
UNAVAILABLE = "unavailable"  # no evidence returned for this instance


def verify_instance(
    instance_evidence: dict,
    nonce: str,
    e2e_pubkey: str,
    config_id: str | None,
    version: str | None,
    chute_id: str,
    chute_gpus: int,
    published: dict,
    product_lines: list,
    digests: PublishedDigests,
) -> str:
    """Run every check on one instance's evidence, print each result, and return its outcome."""
    tee_type = instance_evidence["tee_type"]
    workload = instance_evidence.get("workload")
    expected_report_data, expected_gpu_nonce = expected_values(
        nonce, e2e_pubkey, instance_evidence
    )
    passed = True

    # Verify the platform quote, and the binding in its report_data: the nonce and public key,
    # the workload and evidence when the entry carries workload, and the certificate
    try:
        verified = verify_quote(tee_type, instance_evidence["quote"], product_lines)
        if verified["report_data"][:64] != expected_report_data:
            raise ValueError(
                "report_data mismatch: nonce, E2E public key, workload or evidence "
                "does not match attestation"
            )
        if verified["report_data"][64:128] != cert_public_key_hash(instance_evidence):
            raise ValueError(
                "report_data mismatch: the quote is not bound to this certificate"
            )
        print("  Quote: PASSED")
    except Exception as e:
        print(f"  Quote: FAILED ({e})")
        return FAILED

    # Compare the measurements with the published VM images, and the GPU count with the chute's
    gpu_evidence = json.loads(instance_evidence["gpu_evidence_raw"])
    try:
        entry = match_measurement(published[tee_type], verified["measurements"])
        check_gpu_count(gpu_evidence, chute_gpus, entry)
        print(
            f"  Measurements: PASSED (VM image {entry['version']}, {entry['name']}, "
            f"{len(gpu_evidence)} GPU(s))"
        )
    except ValueError as e:
        print(f"  Measurements: FAILED ({e})")
        return FAILED

    # Compare the workload with the chute, its launch config and its published image digest
    # (VM image 1.6.0 or later)
    binds_image = vm_version(entry) >= (1, 6, 0)
    if binds_image and not workload:
        print(f"  Workload: FAILED (VM image {entry['version']} without workload)")
        passed = False
    elif not binds_image and workload:
        print(
            f"  Workload: FAILED (VM image {entry['version']} does not bind a workload)"
        )
        passed = False
    elif not binds_image:
        print(f"  Workload: NOT BOUND (VM image {entry['version']} is before 1.6.0)")
    else:
        try:
            check_workload_ids(workload, chute_id, config_id)
            if not version:
                raise ValueError(
                    "GET /e2e/instances returned no version for this instance"
                )
            if not digests.matches(chute_id, version, workload["image_digest"]):
                raise ValueError(
                    f"image {workload['image_digest']} is not the one published for "
                    f"version {version}"
                )
            print(
                f"  Workload: PASSED (image {workload['image_digest']}, "
                f"launch config {workload['config_id']})"
            )
        except ValueError as e:
            print(f"  Workload: FAILED ({e})")
            passed = False

    # Verify GPU and NVSwitch evidence, parsed from the strings the quote binds
    try:
        switch_evidence = json.loads(
            instance_evidence.get("nvswitch_evidence_raw") or "[]"
        )
        nvidia_attest("gpu", gpu_evidence, expected_gpu_nonce)
        if switch_evidence:
            nvidia_attest("switch", switch_evidence, expected_gpu_nonce)
        # VM image 1.6.0 or later: exactly the switches the host class passes through
        if binds_image and len(switch_evidence) != entry.get("nvswitch_count"):
            raise ValueError(
                f"{len(switch_evidence)} NVSwitch(es) attested, the host class has "
                f"{entry.get('nvswitch_count')}"
            )
        check_gpu_models(gpu_chips(gpu_evidence), entry)
        print(
            f"  GPU attestation: PASSED ({', '.join(entry['expected_gpus'])}, "
            f"{len(switch_evidence)} NVSwitch(es))"
        )
    except Exception as e:
        print(f"  GPU attestation: FAILED ({e})")
        passed = False

    # Verify key possession via X-Signature (proxy >= 0.2.0; required from VM image 1.6.0)
    try:
        if verify_signature(instance_evidence, nonce):
            print("  Key possession (X-Signature): PASSED")
        elif binds_image:
            print("  Key possession (X-Signature): FAILED (no signature)")
            passed = False
        else:
            print("  Key possession (X-Signature): SKIPPED (attestation proxy < 0.2.0)")
    except ValueError as e:
        print(f"  Key possession (X-Signature): FAILED ({e})")
        passed = False

    if not passed:
        return FAILED
    return IMAGE_VERIFIED if binds_image else PLATFORM_ONLY


def all_accepted(outcomes: dict[str, str], allow_platform_only: bool) -> bool:
    """Whether the run passes: at least one instance covered, and every one image-verified (or,
    when allowed, platform-only)."""
    accepted = {IMAGE_VERIFIED} | ({PLATFORM_ONLY} if allow_platform_only else set())
    return bool(outcomes) and all(o in accepted for o in outcomes.values())


def main():
    parser = argparse.ArgumentParser(
        description="Verify TEE attestation for a Chutes chute"
    )
    parser.add_argument(
        "--api-key",
        default=os.environ.get("CHUTES_API_KEY"),
        help="Chutes API key (default: the CHUTES_API_KEY environment variable)",
    )
    parser.add_argument("--chute-id", required=True, help="Chute ID to verify")
    parser.add_argument(
        "--allow-platform-only",
        action="store_true",
        help="accept instances on a VM image before 1.6.0, which binds no workload",
    )
    args = parser.parse_args()

    api_key = args.api_key
    if not api_key:
        parser.error("an API key is required: pass --api-key or set CHUTES_API_KEY")
    chute_id = args.chute_id
    auth = {"Authorization": f"Bearer {api_key}"}

    # 1. Generate a fresh nonce
    nonce = secrets.token_hex(32)
    print(f"Generated nonce: {nonce}")

    # 2. Get E2E instance public keys, launch configs and versions (a random sample of at most
    # five instances), the chute's GPU count, and the published reference values
    e2e_response = requests.get(
        f"{API_BASE}/e2e/instances/{chute_id}", headers=auth, timeout=TIMEOUT
    )
    if not e2e_response.ok:
        print(
            f"Error fetching E2E instances: {e2e_response.status_code} {e2e_response.text}"
        )
        sys.exit(1)
    instances = {inst["instance_id"]: inst for inst in e2e_response.json()["instances"]}
    print(f"Found keys for {len(instances)} instance(s)")

    chute_response = requests.get(
        f"{API_BASE}/chutes/{chute_id}", headers=auth, timeout=TIMEOUT
    )
    chute_response.raise_for_status()
    chute_gpus = (chute_response.json().get("node_selector") or {}).get("gpu_count", 1)

    published = {}
    for tee_type in ("tdx", "snp"):
        response = requests.get(
            f"{API_BASE}/servers/{tee_type}/measurements", timeout=TIMEOUT
        )
        response.raise_for_status()
        published[tee_type] = response.json()
    response = requests.get(f"{API_BASE}/servers/snp/product_lines", timeout=TIMEOUT)
    response.raise_for_status()
    product_lines = response.json()
    # The published image digests, by chute version (instances on VM image 1.6.0 or later bind
    # theirs). One list for every chute: in a verifier that checks many chutes, create this once
    # and share it.
    digests = PublishedDigests(api_key)

    # 3. Request evidence, including AMD SEV-SNP instances
    evidence_response = requests.get(
        f"{API_BASE}/chutes/{chute_id}/evidence",
        params={"nonce": nonce, "include_amd": "true"},
        headers=auth,
        timeout=EVIDENCE_TIMEOUT,
    )
    if not evidence_response.ok:
        print(
            f"Error fetching evidence: {evidence_response.status_code} {evidence_response.text}"
        )
        sys.exit(1)
    chute_evidence = evidence_response.json()
    evidence = {e["instance_id"]: e for e in chute_evidence["evidence"]}
    print(f"Received evidence for {len(evidence)} instance(s)")

    # 4. Verify each instance there is a key for
    outcomes = {}
    for instance_id, instance in instances.items():
        instance_evidence = evidence.get(instance_id)
        if instance_evidence is None:
            print(f"\nInstance {instance_id}: no evidence returned")
            outcomes[instance_id] = UNAVAILABLE
            continue
        print(f"\nVerifying instance: {instance_id} ({instance_evidence['tee_type']})")
        outcomes[instance_id] = verify_instance(
            instance_evidence,
            nonce,
            instance["e2e_pubkey"],
            instance.get("config_id"),
            instance.get("version"),
            chute_id,
            chute_gpus,
            published,
            product_lines,
            digests,
        )

    print("\nSummary:")
    for instance_id, outcome in outcomes.items():
        print(f"  {instance_id}: {outcome}")
    uncovered = len(set(evidence) - set(instances))
    if uncovered:
        print(
            f"  {uncovered} other instance(s) returned evidence but were not in this run's key "
            "sample, so were not verified"
        )
    sys.exit(0 if all_accepted(outcomes, args.allow_platform_only) else 1)


if __name__ == "__main__":
    main()
