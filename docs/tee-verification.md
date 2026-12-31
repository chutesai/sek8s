# TEE Evidence Verification

Chutes runs workloads inside confidential VMs (Intel TDX and AMD SEV-SNP) with NVIDIA GPUs attached. For any instance you can request a fresh hardware quote, bound to a nonce you choose, and verify its signatures yourself against Intel, AMD and NVIDIA. Then compare it with the reference values Chutes publishes: the measurements of the VM images it has released, the minimum SEV-SNP firmware levels, and each instance's chute version, launch config and GPU count. Those values come from Chutes; [Reproducing the Guest Image Measurements](reproducing-measurements.md) lets you check the measurements yourself.

- **To check a chute now,** follow the [Quick start](#quick-start).
- **To build your own verifier,** the [Verification Guide](#verification-guide) explains each check.
- **To update a verifier or a copy of the script you already have** for the new layout of NVIDIA's GPU reports, see [Updating an Existing Verifier](#updating-an-existing-verifier).
- **To rebuild the VM image and reproduce the published measurements yourself,** see [Reproducing the Guest Image Measurements](reproducing-measurements.md).

## Contents

- [Quick start](#quick-start)
  - [What the script checks](#what-the-script-checks)
- [How It Works](#how-it-works)
- [Key Concepts](#key-concepts)
- [Verification Guide](#verification-guide)
  - [Step 1: Generate a Nonce](#step-1-generate-a-nonce)
  - [Step 2: Get Instance Public Keys](#step-2-get-instance-public-keys)
  - [Step 3: Request Evidence](#step-3-request-evidence)
  - [Step 4a: Verify an Intel TDX Quote](#step-4a-verify-an-intel-tdx-quote)
  - [Step 4b: Verify an AMD SEV-SNP Report](#step-4b-verify-an-amd-sev-snp-report)
  - [Step 5: Compare the Measurements](#step-5-compare-the-measurements)
  - [Step 5b: Verify the Workload](#step-5b-verify-the-workload)
  - [Step 6: Verify NVIDIA GPU Evidence](#step-6-verify-nvidia-gpu-evidence)
  - [Step 7: Verify Key Possession (X-Signature)](#step-7-verify-key-possession-x-signature)
- [Best Practices](#best-practices)
  - [Verify each instance once](#verify-each-instance-once)
- [Updating an Existing Verifier](#updating-an-existing-verifier)
- [Published Reference Values](#published-reference-values)
- [API Reference](#api-reference)
- [End-to-End Encryption (E2E)](#end-to-end-encryption-e2e)
- [Dependencies](#dependencies)

## Quick start

You need a Chutes API key and the ID of a chute that runs in a TEE.

### 1. Get a quote

```bash
CHUTE=<chute-id>
NONCE=$(openssl rand -hex 32)

curl -s "https://api.chutes.ai/chutes/$CHUTE/evidence?nonce=$NONCE&include_amd=true" \
  -H "Authorization: Bearer $CHUTES_API_KEY" | jq '.evidence[] | {instance_id, tee_type}'
```

Each entry in `evidence` is one running instance: its quote (`tee_type` says Intel `tdx` or AMD `snp`), its GPU evidence and, on VM image 1.6.0 or later, the workload it runs: the digest of its container image, its chute and its launch config. Public chutes need no API key for this request. Each caller may fetch a given chute's evidence once a minute.

### 2. Verify it

[`tools/tee-verify/verify_chute.py`](../tools/tee-verify/verify_chute.py) verifies the instances of a chute that the API returns keys for (up to five per run): the quote's signature, its binding to your nonce, its measurements against the published VM images, the workload (image digest, chute and launch config), the GPU evidence and the responder's key. Download it with its requirements, install them in a virtual environment, and run it:

```bash
mkdir chutes-verify && cd chutes-verify
curl -fsSLO https://raw.githubusercontent.com/chutesai/sek8s/main/tools/tee-verify/verify_chute.py
curl -fsSLO https://raw.githubusercontent.com/chutesai/sek8s/main/tools/tee-verify/requirements.txt
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

export CHUTES_API_KEY=<your-api-key>
python verify_chute.py --chute-id <chute-id>
```

It prints one block per instance and a summary:

```
Generated nonce: <64 hex characters>
Found keys for 1 instance(s)
Received evidence for 1 instance(s)

Verifying instance: <instance-id> (tdx)
  Quote: PASSED
  Measurements: PASSED (VM image 1.6.0, 8xh200 [<host profile>], 8 GPU(s))
  Workload: PASSED (image sha256:<64 hex characters>, launch config <config-id>)
  GPU attestation: PASSED (h200, 4 NVSwitch(es))
  Key possession (X-Signature): PASSED

Summary:
  <instance-id>: image-verified
```

Each instance it covers ends as `image-verified` (every check passed, including the workload), `platform-only` (every check passed on a VM image before 1.6.0, which binds no workload), `unavailable` (no evidence returned) or `FAILED`. The script exits 0 only if every covered instance is `image-verified`; pass `--allow-platform-only` to accept `platform-only` too.

The script covers the instances whose keys the API returned: [`GET /e2e/instances/{chute_id}`](#get-e2e-instances) returns at most five, chosen at random (every instance for an account with the `e2e_all_instances` role). For a chute with more instances, a run verifies a sample of them, and the summary counts the others.

The script is also a template: each step of the [Verification Guide](#verification-guide) names the function in it that makes that check, so you can lift what you need into your own verifier.

### What the script checks

| Check                                         | What It Proves                                                                                                                          |
| --------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- |
| Intel TDX quote signature (DCAP)              | The workload is running inside a genuine Intel TDX enclave on real hardware.                                                            |
| TDX status `UpToDate` with no advisories      | The platform's firmware and TDX module are current, and no Intel security advisory applies to them.                                    |
| SEV-SNP report signature, chained to the pinned ARK | The workload is running inside a genuine AMD SEV-SNP guest, on the chip named in the report.                                     |
| SEV-SNP chain not revoked                     | AMD has not revoked the signing key (ASK) the chip's key chains through.                                                               |
| SEV-SNP TCB, platform and mitigation bits     | The chip's firmware meets the minimums AMD's security bulletins set, at launch and now (reported, committed and launch TCB), and the mitigations they require are active. |
| `SHA256(nonce + e2e_pubkey)` bound in `report_data` | The attestation is fresh (nonce) and the E2E public key was generated inside the attested TEE (not substituted by a man-in-the-middle). |
| Image digest bound in `report_data` and equal to the published one (VM image 1.6.0 or later) | The instance runs exactly the container image whose digest Chutes publishes for the chute. |
| Chute ID and launch config ID bound in `report_data` and equal to the expected ones (VM image 1.6.0 or later) | The quote came from a pod of the chute you asked about, started with the launch config the API lists for this instance (see [Chute and Launch Config](#key-concepts)). |
| Certificate public key bound in `report_data` | The certificate the evidence came with belongs to the attested VM; with the signature check, the response came from it. |
| GPU and NVSwitch evidence bound in `report_data` (VM image 1.6.0 or later) | The GPU and NVSwitch evidence returned is exactly what this instance's VM produced, covering the GPUs the instance holds, not evidence taken from another machine. |
| Debug mode disabled (TDX attributes, SEV-SNP policy) | The guest is running in production mode, not a debug configuration that would let the host inspect its memory. The SEV-SNP policy must be exactly `0x30000`. |
| SEV-SNP migration disabled                    | The guest cannot be moved to another host, where the attestation would no longer describe where it runs.                               |
| Measurements match a published VM image       | The VM is running software Chutes has released, not merely some software on genuine hardware.                                         |
| GPU evidence count matches the chute          | Every GPU the chute uses is present and attested, and the host class has that many.                                                    |
| GPU models match the host class               | Each GPU's signed attestation report names the chip of a model the matched VM image's host class has (`expected_gpus`).               |
| NVIDIA GPU attestation                        | The GPUs are genuine NVIDIA hardware, isolated from the host (the host cannot access GPU memory).                                       |
| RSA signature over `attested_body`            | The entity that returned the response holds the TLS private key corresponding to the attested certificate, and signed a response carrying the quote verified and your nonce (key-possession proof). Required from VM image 1.6.0. |


Matching a published measurement proves the VM runs an image Chutes has released. That the published values come from the public source is a separate question, which [Reproducing the Guest Image Measurements](reproducing-measurements.md) lets you check yourself.

## How It Works

1. The caller generates a random nonce (32 bytes, hex-encoded).
2. The caller requests evidence from the Chutes API, passing the nonce.
3. Chutes retrieves a fresh quote and GPU attestation evidence from the instance, bound to the caller's nonce and the instance's E2E public key.
4. The caller receives the evidence and verifies it independently:
  - **The platform quote** -- an Intel TDX quote, verified via Intel's DCAP (Data Center Attestation Primitives) infrastructure, or an AMD SEV-SNP attestation report, verified against AMD's key chain. Either proves the workload runs in a genuine confidential VM.
  - **The measurements** -- compared with the values Chutes publishes, proving the VM is running software Chutes has released.
  - **NVIDIA GPU evidence** -- verified via the NVIDIA Attestation SDK, proving the GPUs are genuine NVIDIA hardware isolated from the host.
5. The caller verifies that the quote's `report_data` is bound to `SHA256(nonce + e2e_pubkey)`, which proves both freshness (nonce) and that the E2E public key was generated inside the attested TEE. On VM image 1.6.0 or later, `report_data` binds that value together with the workload (image digest, chute ID and launch config ID) and the GPU and NVSwitch evidence (see [report_data](#key-concepts)).
6. For instances on VM image 1.6.0 or later, the quote also binds the workload the instance runs. The caller compares the image digest with the one Chutes publishes for the chute, the chute ID with the chute it asked about, and the launch config ID with the one the API lists for the instance.

> **Workload attestation (VM image 1.6.0).** From VM image 1.6.0, the quote of an instance binds the registry digest of the container image the instance runs, its chute and launch config IDs, and the exact GPU and NVSwitch evidence returned with it. The evidence carries these as `workload.image_digest`, `workload.chute_id` and `workload.config_id`, and the evidence strings as `gpu_evidence_raw` and `nvswitch_evidence_raw`. For those instances the first 32 bytes of `report_data` are no longer `SHA256(nonce + e2e_pubkey)` itself but a hash of that value, the workload and the evidence (see [report_data](#key-concepts) and [Step 5b](#step-5b-verify-the-workload)). The GPU evidence covers exactly the GPUs the instance holds. A verifier written for the earlier layout reports a `report_data` mismatch on these instances until it is updated. Instances on earlier VM images are unchanged, and a verifier can support both: an evidence entry that carries `workload` uses the new layout. Accept `workload` only from an instance whose matched measurement is VM image 1.6.0 or later, and require it there ([Step 5b](#step-5b-verify-the-workload)).

> **AMD SEV-SNP rollout.** AMD instances are new. So that verifiers written for TDX keep working, the evidence endpoints leave AMD instances out unless you pass `include_amd=true`. The default will change to include them on a date announced in advance; responses that leave an AMD instance out will then carry `Deprecation` and `Sunset` headers naming it. Every entry carries `tee_type`, so a verifier can tell the two apart; update yours to handle `snp` (see [Step 4b](#step-4b-verify-an-amd-sev-snp-report)) and pass `include_amd=true`.

## Key Concepts

**Nonce** -- A 64 hex character (32 byte) freshness token generated by the caller. Combined with the instance's E2E public key and hashed into the quote's `report_data` field and the GPU evidence, preventing replay attacks. Must be cryptographically random.

**TEE Type** -- `tdx` (Intel TDX) or `snp` (AMD SEV-SNP): the platform that produced an instance's quote. Returned as `tee_type` on every evidence entry.

**TDX Quote** -- An Intel TDX attestation quote that cryptographically proves the workload runs inside a genuine TDX enclave. Contains hardware measurements (MRTD, RTMR0-3), a `report_data` field, and a signature verifiable via Intel DCAP.

**SEV-SNP Report** -- An AMD SEV-SNP attestation report (1184 bytes), signed by the chip's VCEK (Versioned Chip Endorsement Key), which chains to AMD's root key. Contains the launch measurement (`MEASUREMENT`), a `report_data` field, the guest policy, and the firmware versions (TCB) the platform runs.

**Measurement** -- The values a VM image produces when it boots on a given host class: MRTD and RTMR0-3 on TDX, the launch digest on SEV-SNP. Chutes publishes the measurements of every image it accepts (see [Published Reference Values](#published-reference-values)); a quote whose values match one proves the VM runs that image.

**report_data** -- 64 bytes the guest places in the quote, signed by the hardware along with everything else. The first 32 bytes (64 hex characters) bind the caller's nonce and the instance's encryption key to the hardware attestation, and on VM image 1.6.0 or later the instance's workload as well. The second 32 bytes are the SHA-256 of the public key (DER `SubjectPublicKeyInfo`) of the `certificate` the evidence came with, which [Step 7](#step-7-verify-key-possession-x-signature) proves the responder holds. The layout is the same on both platforms:

| Evidence entry | First 32 bytes of `report_data` |
| --- | --- |
| Without `workload` (VM image before 1.6.0) | `n = SHA256(nonce + e2e_pubkey)` |
| With `workload` (VM image 1.6.0 or later) | `SHA256(n ‖ d ‖ c ‖ k ‖ g ‖ s)`, with `n` as above, `d` the image digest, `c = SHA256(chute_id)`, `k = SHA256(config_id)`, `g = SHA256(gpu_evidence_raw)` and `s = SHA256(nvswitch_evidence_raw)` |

`n` is the SHA-256 of two strings joined as text: the nonce (64 hex characters) followed by the E2E public key (base64). The second step is over raw bytes: the 32 bytes of `n`, the 32 bytes of the digest (the hex after `sha256:` in `workload.image_digest`), `c` and `k`, the 32-byte SHA-256 of the `workload.chute_id` and `workload.config_id` strings (UTF-8), then `g` and `s`, the 32-byte SHA-256 of the `gpu_evidence_raw` and `nvswitch_evidence_raw` strings exactly as the evidence entry gives them (UTF-8), 192 bytes in all. Hash the strings as given: re-serialising `gpu_evidence` does not reproduce them.

**Image Digest** -- The registry digest (`sha256:...`) of the container image a chute's instances run. On VM image 1.6.0 or later the VM reads it from its container runtime for the instance that requested the quote and binds it into `report_data`, so the quote attests which image is running. Chutes publishes the digest it recorded for each version of each chute (see [Chute Image Digests](#chute-image-digests)); a chute gets a new version, and usually a new digest, when its image is rebuilt or updated, and each instance keeps the version it started with. The quote proves which image runs, and the VM code that reads and binds the digest is open source and covered by the published measurements. The digest identifies the image, not the chute: several chutes can run on the same image (an inference engine build, for example), and a chute's code is delivered to the instance when it starts, not built into the image. Which chute the instance serves is bound separately (see Chute and Launch Config). Chute images are also not built reproducibly, so a third party cannot rebuild one and arrive at the same digest.

**Chute and Launch Config** -- On VM image 1.6.0 or later the quote also binds `workload.chute_id` and `workload.config_id`: the chute the pod runs and the launch config it was started with. The VM reads both from the pod's labels, which it admits only when they match the chute and launch config of the pod's API-signed launch token. A matching `chute_id` proves the quote came from a pod of the chute you asked about, not another chute on the same image. A matching `config_id`, compared with the one [`GET /e2e/instances/{chute_id}`](#get-e2e-instances) lists for the instance, proves the quote came from the pod Chutes launched as that instance.

**GPU Evidence** -- Per-GPU NVIDIA attestation evidence proving the GPUs are genuine NVIDIA hardware isolated from the host. Verified via the NVIDIA Remote Attestation SDK. There is one entry per GPU the instance's container holds, so the count must match the chute's `node_selector.gpu_count` (from `GET /chutes/{chute_id}`), which can be no more than the measurement's `gpu_count`, the GPUs the host class passes through.

**E2E Public Key** -- An ML-KEM 768 (post-quantum) public key generated by the instance at startup inside the TEE. Used for end-to-end encryption of requests and responses. Because it is hashed into the quote's `report_data`, a successful attestation proves this key was generated inside the attested TEE environment.

**Certificate** -- The TLS certificate (base64-encoded DER) of the server hosting the instance. Its public key is attested (the quote binds to it) and is the key whose corresponding private key signed the `signature` field, closing the key-possession proof.

**Signature** -- A base64-encoded RSA-PKCS1v15-SHA256 signature of `attested_body`, signed by the host TLS private key. Present on attestation proxy >= 0.2.0. Verifying this against the certificate's public key proves the entity that returned the response is in possession of the private key attested to in the quote — a direct proof of responder identity.

**Attested Body** -- The base64-encoded raw response bytes returned by the attestation proxy — the exact byte sequence that `signature` covers. Required for signature verification since the Chutes API re-serializes the data before returning it to clients. Present when `signature` is present.

**Dynamic Instances** -- Chutes scales instances up and down based on demand, so new instances can appear at any time and existing ones can stop. Each instance needs verifying once, when you first see it; see [Verify each instance once](#verify-each-instance-once).

## Verification Guide

This section walks through each check the [Quick start](#2-verify-it) script makes, for building your own verifier. The snippets show the essentials; each step names the function in [`verify_chute.py`](../tools/tee-verify/verify_chute.py) that implements it in full. The endpoints are described in the [API Reference](#api-reference). Steps 4a and 4b are per platform: follow the one matching each entry's `tee_type`.

### Step 1: Generate a Nonce

Generate a cryptographically random 32-byte nonce, hex-encoded to 64 characters:

```python
import secrets

nonce = secrets.token_hex(32)  # 64 hex characters
```

Or from the command line:

```bash
openssl rand -hex 32
```

### Step 2: Get Instance Public Keys

Retrieve the E2E public keys for the chute's instances. You will need these to verify the attestation evidence.

```python
import requests

API_KEY = "your-api-key"
CHUTE_ID = "your-chute-id"

e2e_response = requests.get(
    f"https://api.chutes.ai/e2e/instances/{CHUTE_ID}",
    headers={"Authorization": f"Bearer {API_KEY}"},
)
if not e2e_response.ok:
    print(f"Error {e2e_response.status_code}: {e2e_response.text}")
    raise SystemExit(1)
e2e_data = e2e_response.json()

# instance_id -> the instance's e2e_pubkey, config_id (its launch config) and version
instances = {inst["instance_id"]: inst for inst in e2e_data["instances"]}
```

The response holds at most five instances, chosen at random on each request (every instance for an account with the `e2e_all_instances` role). Verify the instances it names; an instance missing from one response may simply not have been chosen.

### Step 3: Request Evidence

**Using curl:**

```bash
NONCE=$(openssl rand -hex 32)

curl "https://api.chutes.ai/chutes/{chute_id_or_name}/evidence?nonce=$NONCE&include_amd=true" \
  -H "Authorization: Bearer $CHUTES_API_KEY"
```

**Using Python:**

```python
evidence_response = requests.get(
    f"https://api.chutes.ai/chutes/{CHUTE_ID}/evidence",
    params={"nonce": nonce, "include_amd": "true"},
    headers={"Authorization": f"Bearer {API_KEY}"},
)
if not evidence_response.ok:
    print(f"Error {evidence_response.status_code}: {evidence_response.text}")
    raise SystemExit(1)
data = evidence_response.json()
```

Each entry's `tee_type` says how to verify its `quote`: `tdx` with Step 4a, `snp` with Step 4b.

### Step 4a: Verify an Intel TDX Quote

In [`verify_chute.py`](../tools/tee-verify/verify_chute.py): `verify_tdx_quote`, `expected_values` and `cert_public_key_hash`.

The TDX quote proves the workload is running inside a genuine Intel TDX enclave. Verification uses the `dcap-qvl` Python library, which validates the quote's cryptographic signature against Intel's DCAP collateral (certificate chain, TCB info, etc.).

```python
import base64
import hashlib
import json
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from dcap_qvl import INTEL_PCS_URL, get_collateral_and_verify

instance_evidence = data["evidence"][0]  # or data for the single-instance endpoint
quote_bytes = base64.b64decode(instance_evidence["quote"])

# Verify the quote signature against Intel's DCAP collateral. This contacts Intel's
# Provisioning Certification Service to fetch the collateral needed for verification.
# Pass the URL explicitly: called with no URL, dcap-qvl defaults to a third-party PCCS
# mirror rather than Intel itself. The collateral is Intel-signed and its signature is
# checked here either way, so a mirror cannot forge a pass -- but going to the source
# means one less party who can make your verification fail.
verified_report = await get_collateral_and_verify(quote_bytes, INTEL_PCS_URL)
report = json.loads(verified_report.to_json())

# The TD report: "TD10" for a version 4 quote, "TD15" (with the TD10 fields under "base")
# for a version 5 quote.
td_report = report["report"].get("TD10") or report["report"]["TD15"]["base"]
```

Intel serves the collateral these calls need (TCB info, QE identity, PCK CRL) without a
subscription key. If you verify at volume, cache the responses -- they are keyed only by
platform FMSPC, not per host, so a handful of objects covers an entire fleet, and Intel
answers with HTTP 429 when throttling.

After verification, check the following:

**1. The platform must be up to date, with no security advisories:**

`status` must be `UpToDate` and `advisory_ids` must be empty. Intel reports a host affected by a security advisory with its advisory IDs even when its status is otherwise acceptable, and Chutes refuses any such host.

```python
status = report.get("status", "Unknown")
assert status == "UpToDate", f"Quote verification status: {status}"
assert not report.get("advisory_ids"), f"Intel advisories apply: {report['advisory_ids']}"
```

> **"No matching TCB level found."** On hosts running a newer TDX module generation, `dcap-qvl` may raise this error. It comes from how `dcap-qvl` matches TCB levels ([dcap-qvl issue #124](https://github.com/Phala-Network/dcap-qvl/issues/124)): it compares all 16 TEE TCB components against the platform levels, rather than resolving the two TDX-module components through Intel's TDX Module Identity algorithm. It is raised only after every signature has been checked, so it does not indicate a forged quote. Chutes resolves the status with the TDX Module Identity algorithm and applies the same `UpToDate`-with-no-advisories rule to the result. A verifier without that resolution will reject these hosts: a false negative, not a sign of tampering.

**2. Debug mode must be disabled:**

The TD must not be running in debug mode. Debug mode is indicated by bit 0 of `td_attributes`:

```python
# td_attributes is hex-encoded in little-endian (memory) byte order
attr_value = int.from_bytes(bytes.fromhex(td_report["td_attributes"]), byteorder="little")
assert not attr_value & 1, "TD is running in debug mode"
```

**3. Verify the nonce and E2E public key binding:**

The instance computes `n = SHA256(nonce + e2e_pubkey)`. This binds both the caller's nonce (freshness) and the instance's E2E public key (identity) to the hardware attestation. On a VM image before 1.6.0, `n` is the first 64 hex characters of the quote's `report_data`. On VM image 1.6.0 or later the VM adds the digest of the image the instance runs, the hashes of its chute and launch config IDs and the hashes of the GPU and NVSwitch evidence it returned, and those characters are `SHA256(n ‖ d ‖ c ‖ k ‖ g ‖ s)` over raw bytes; the evidence entry then carries `workload`.

```python
def expected_values(nonce: str, e2e_pubkey: str, entry: dict) -> tuple[str, str]:
    """What the quote's report_data and the GPU evidence must carry for this evidence entry."""
    # n: SHA256 of the nonce and the E2E public key, joined as text
    n = hashlib.sha256((nonce + e2e_pubkey).encode()).hexdigest().lower()
    workload = entry.get("workload")
    if not workload:
        return n, n
    # With workload: SHA256 over the 32 bytes of n, the 32 bytes of the image digest, the
    # SHA256 of the chute and launch config IDs, and the SHA256 of each evidence string
    # exactly as given
    digest = bytes.fromhex(workload["image_digest"].removeprefix("sha256:"))
    chute = hashlib.sha256(workload["chute_id"].encode()).digest()
    config = hashlib.sha256(workload["config_id"].encode()).digest()
    gpu = hashlib.sha256(entry["gpu_evidence_raw"].encode()).digest()
    switch = hashlib.sha256(entry["nvswitch_evidence_raw"].encode()).digest()
    bound = bytes.fromhex(n) + digest + chute + config + gpu + switch
    return hashlib.sha256(bound).hexdigest(), n


def cert_public_key_hash(entry: dict) -> str:
    """What the second half of report_data must be: SHA256 of the certificate's public key."""
    cert = x509.load_der_x509_certificate(base64.b64decode(entry["certificate"]))
    public_key = cert.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(public_key).hexdigest()


e2e_pubkey = instances[instance_evidence["instance_id"]]["e2e_pubkey"]
expected_report_data, expected_gpu_nonce = expected_values(nonce, e2e_pubkey, instance_evidence)

report_data = td_report["report_data"].lower()
assert report_data[:64] == expected_report_data, (
    "report_data mismatch -- the nonce, E2E public key, workload or evidence does not "
    "match the attestation"
)
assert report_data[64:128] == cert_public_key_hash(instance_evidence), (
    "report_data mismatch -- the quote is not bound to this certificate"
)
```

On VM image 1.6.0 or later, verify `gpu_evidence` and the NVSwitch evidence in Step 6 from the parsed strings this check covered (`json.loads(entry["gpu_evidence_raw"])`), so what you verify is what the quote binds.

`workload` is the VM's statement of which image, chute and launch config the instance runs; the comparison above proves the quote covers it. [Step 5b](#step-5b-verify-the-workload) checks that they are the ones you expect, and that an instance on VM image 1.6.0 or later did not come without them.

Read `report_data` from the verified report rather than at fixed byte offsets in the quote: a version 5 quote places the TD report 6 bytes later than a version 4 quote.

This check is critical because it proves:

- The attestation is fresh (your nonce is included in the hash).
- The E2E public key was generated inside the attested TEE (the key is included in the hash that the TEE signed).
- No one has substituted a different public key (any change to the key would change the hash).

The registers to compare in Step 5 are `td_report["mr_td"]` and `td_report["rt_mr0"]` through `td_report["rt_mr3"]`.

### Step 4b: Verify an AMD SEV-SNP Report

An SEV-SNP report proves the workload is running inside a genuine SEV-SNP guest. There is no counterpart to `dcap-qvl` for SEV-SNP in Python, so the script uses `cryptography` directly. It follows the same checklist Chutes applies, in this order:

1. **Report shape**: version 3 or 5, ECDSA P-384 signature, produced at VMPL 0.
2. **Guest policy**: exactly `0x30000`, the policy Chutes launches guests with: SMT allowed and the reserved bit 17 set; debugging, migration and every other option off. The host sets the policy and it is not part of the launch measurement, so the report is the only place it is checked.
3. **Signing key**: the report must be signed by the chip's own VCEK. A VLEK is issued to a cloud provider rather than derived from the chip, so it binds nothing to the hardware.
4. **Variant**: the report's CPUID family, model and stepping must match an accepted variant in `GET /servers/snp/product_lines`.
5. **Key chain**: fetch the VCEK (for the report's chip and claimed TCB), the ASK/ARK chain, and the CRL from AMD's Key Distribution Service (KDS). The ARK must match the published `ark_fingerprint`, each certificate must be signed by the next, and all must be within their validity periods.
6. **Revocation**: the CRL must be signed by the ARK, be within its `nextUpdate`, and not list the ASK.
7. **Chip and TCB binding**: the VCEK's hardware ID must equal the report's `CHIP_ID`, and its SPL extensions must equal the report's `REPORTED_TCB`.
8. **Signature**: the VCEK must have signed the report. AMD stores the signature's `r` and `s` as 72-byte little-endian fields.
9. **Requirements**: the reported, committed and launch TCB must each meet the variant's `min_tcb` (microcode loaded after launch raises the reported TCB alone), and the listed `PLATFORM_INFO` and mitigation-vector bits must be set.

The full implementation is `verify_snp_report` in [`verify_chute.py`](../tools/tee-verify/verify_chute.py).

Use it with the published product lines, then check the nonce and E2E public key binding exactly as on TDX:

```python
from verify_chute import verify_snp_report

product_lines = requests.get("https://api.chutes.ai/servers/snp/product_lines").json()

instance_evidence = data["evidence"][0]
snp = verify_snp_report(base64.b64decode(instance_evidence["quote"]), product_lines)

e2e_pubkey = instances[instance_evidence["instance_id"]]["e2e_pubkey"]
# expected_values and cert_public_key_hash are defined in Step 4a; the layout is the same on
# both platforms
expected_report_data, expected_gpu_nonce = expected_values(nonce, e2e_pubkey, instance_evidence)
assert snp["report_data"][:64] == expected_report_data, "report_data mismatch"
assert snp["report_data"][64:128] == cert_public_key_hash(instance_evidence), (
    "report_data mismatch -- the quote is not bound to this certificate"
)
```

AMD's KDS may rate-limit requests (HTTP 429 with `Retry-After`). If you verify at volume, cache its responses: a VCEK never changes for a given chip and TCB, and the chain changes only when AMD reissues it. Re-fetch the CRL at least hourly; it carries its own `nextUpdate`.

### Step 5: Compare the Measurements

In [`verify_chute.py`](../tools/tee-verify/verify_chute.py): `match_measurement` and `check_gpu_count`.

A valid signature proves the quote came from genuine hardware; it says nothing about what software is running. For that, the quote's measurements must match one Chutes has published for an image it accepts:

```python
PUBLISHED = {
    "tdx": (
        "https://api.chutes.ai/servers/tdx/measurements",
        ("mrtd", "rtmr0", "rtmr1", "rtmr2", "rtmr3"),
    ),
    "snp": ("https://api.chutes.ai/servers/snp/measurements", ("measurement",)),
}


def match_measurement(tee_type: str, observed: dict) -> dict:
    """The published measurement the quote's values match. ``observed`` maps each field name
    to the verified value: from Step 4a's td_report, or Step 4b's result."""
    url, fields = PUBLISHED[tee_type]
    response = requests.get(url)
    response.raise_for_status()
    for entry in response.json():
        if all(entry[f].upper() == observed[f].upper() for f in fields):
            return entry
    raise ValueError("measurements match no published VM image")


# TDX: the registers from Step 4a's verified report
entry = match_measurement(
    "tdx",
    {
        "mrtd": td_report["mr_td"],
        "rtmr0": td_report["rt_mr0"],
        "rtmr1": td_report["rt_mr1"],
        "rtmr2": td_report["rt_mr2"],
        "rtmr3": td_report["rt_mr3"],
    },
)
# SEV-SNP: the launch digest from Step 4b
entry = match_measurement("snp", {"measurement": snp["measurement"]})
print(f"Running VM image {entry['version']} ({entry['name']})")

# One evidence entry per GPU the instance's container holds: the chute's GPU count, which the
# host class must have at least as many of
chute = requests.get(
    f"https://api.chutes.ai/chutes/{CHUTE_ID}",
    headers={"Authorization": f"Bearer {API_KEY}"},
)
chute.raise_for_status()
chute_gpus = (chute.json().get("node_selector") or {}).get("gpu_count", 1)
gpu_count = len(json.loads(instance_evidence["gpu_evidence_raw"]))
assert gpu_count == chute_gpus, f"{gpu_count} GPUs attested, the chute uses {chute_gpus}"
assert chute_gpus <= entry["gpu_count"], "the chute uses more GPUs than the host class has"
```

Use the verified values from Step 4a or 4b, never values read from the quote before its signature is checked. Each of the matched entry's `fingerprints` joins to `GET /servers/tdx/host_profiles` if you want to regenerate the measurement from the host class's inputs yourself.

### Step 5b: Verify the Workload

For an instance on VM image 1.6.0 or later, the quote covers the workload the instance runs (Step 4a or 4b checked that). What remains: that an instance on such an image did come with `workload`, that an instance on an earlier image did not, that `chute_id` is the chute you asked about, that `config_id` is the one Step 2 listed for the instance, and that the digest is the one Chutes publishes for the instance's version of the chute.

Get the published digests from [`GET /chutes/image_digests`](#chute-image-digests): one request covers every public chute. Fetch it once and reuse it for every chute and instance you verify, not once per instance: the API caches it for a minute and rate limits each client IP, so per-instance requests gain nothing and soon get a 429. Each chute lists its digest per version: its current version, and every version an instance still runs. Look the digest up by the instance's `version` from Step 2, so an instance still on the previous release passes during a rolling update. Refetch only when a digest does not match, in case the chute's image was just updated. Private chutes are not in the list; for one you can access, `GET /chutes/{chute_id}` gives the current version (`version`) and its digest (`image.digest`), which covers only instances on the current version.

```python
def vm_version(entry: dict) -> tuple[int, ...]:
    """The X.Y.Z of the matched measurement's VM image version, ignoring any suffix."""
    return tuple(int(part) for part in entry["version"].split("-")[0].split(".")[:3])


workload = instance_evidence.get("workload")

# The VM image version comes from the measurements the quote matched in Step 5, so it is
# attested. From 1.6.0 the VM always binds the workload; an entry without it is not valid.
# Before 1.6.0 the VM binds none, so a workload on such an entry was not computed by the VM
# and is not valid either.
if vm_version(entry) >= (1, 6, 0):
    assert workload, "VM image 1.6.0 or later, but the evidence carries no workload"
else:
    assert not workload, "VM image before 1.6.0, which does not bind a workload, but the evidence carries workload"

if workload:
    assert workload["chute_id"] == chute_id, "the quote is for another chute"
    # config_id: the instance's launch config, from GET /e2e/instances in Step 2
    expected_config = instances[instance_evidence["instance_id"]].get("config_id")
    assert expected_config and workload["config_id"] == expected_config, (
        "the quote is for another launch config than the API lists for this instance"
    )
    # published: chute ID -> version -> digest, from GET /chutes/image_digests, fetched once
    # per run; version: the instance's, from GET /e2e/instances in Step 2
    version = instances[instance_evidence["instance_id"]]["version"]
    assert published[chute_id].get(version) == workload["image_digest"], (
        "the instance runs an image other than the one published for the chute"
    )
```

`check_workload_ids` in [`verify_chute.py`](../tools/tee-verify/verify_chute.py) makes the ID checks, and `PublishedDigests` holds the digest list by chute and version: it pages through `GET /chutes/image_digests`, falls back to the chute's current `version` and `image.digest` for a private one, and refetches at most once a minute when a digest does not match.

Take the VM image version from the matched measurement, not from the presence of `workload`: the measurement is what the hardware signed, in both directions. An instance can legitimately report the chute's previous digest for a short time after the chute's image is updated, until it is replaced.

### Step 6: Verify NVIDIA GPU Evidence

In [`verify_chute.py`](../tools/tee-verify/verify_chute.py): `nvidia_attest`, `gpu_chips` and `check_gpu_models`.

The GPU evidence proves the instance is using genuine NVIDIA GPUs that are isolated from the host. NVIDIA's Remote Attestation Service (NRAS) verifies it: you send it the evidence, and it returns tokens signed with a key NVIDIA publishes. Checking them needs only `requests` and `cryptography`; NVIDIA's Python `nv-attestation-sdk` is deprecated and is not used.

The GPU evidence is bound to `n = SHA256(nonce + e2e_pubkey)` on both platforms, with or without `workload`. The workload and the evidence hashes are added to the quote's `report_data` only, so on VM image 1.6.0 or later the GPU evidence nonce and the quote's `report_data` differ. Use the second value `expected_values` returned in Step 4a or 4b. The NVSwitch evidence (VM image 1.6.0 or later; `[]` on a host without NVSwitches) carries the same nonce and is verified the same way, at the switch endpoint.

Send GPU evidence to `/v4/attest/gpu` with claims version 4.0, which covers the GPU reports of every NVIDIA driver. NVSwitch evidence goes to `/v3/attest/switch` with claims version 2.0.

NRAS replies with an overall token and one token per device. Accept the evidence only if:

- every token's ES384 signature verifies with the key its `kid` names in `https://nras.attestation.nvidia.com/.well-known/jwks.json` (the first `x5c` certificate), its `iss` is NRAS and it has not expired;
- the overall token's `submods` holds the SHA-256 of each device token, one per device you sent;
- the overall token and every device token carry your nonce as `eat_nonce` (a device token's nonce is the one in that device's report);
- the overall token's `x-nvidia-overall-att-result` is `true`;
- each GPU's token states that its three certificate chains are valid and not revoked. `x-nvidia-gpu-attestation-report-cert-chain`, `x-nvidia-gpu-driver-rim-cert-chain` and `x-nvidia-gpu-vbios-rim-cert-chain` are objects, and each must have the four values of `VALID_CHAIN` below. `x-nvidia-cert-status` covers only the dates: a revoked certificate shows in the OCSP values.

```python
import hashlib
import json

import requests

NRAS_URL = "https://nras.attestation.nvidia.com"
NRAS_REQUESTS = {"gpu": ("v4/attest/gpu", "4.0"), "switch": ("v3/attest/switch", "2.0")}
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


def nvidia_attest(device: str, evidence: list, nonce: str) -> None:
    """device is "gpu" or "switch"; raises unless NRAS attests every device for this nonce."""
    if device == "gpu":
        arch = evidence[0]["arch"]  # every GPU of an instance has the same arch
        evidence_list = [{"evidence": e["evidence"], "certificate": e["certificate"]} for e in evidence]
    else:
        arch, evidence_list = "LS10", evidence
    path, claims_version = NRAS_REQUESTS[device]
    response = requests.post(
        f"{NRAS_URL}/{path}",
        json={"nonce": nonce, "evidence_list": evidence_list, "arch": arch, "claims_version": claims_version},
        timeout=30,
    )
    response.raise_for_status()
    (_, overall_token), device_tokens = response.json()

    # nras_claims: verify the token's ES384 signature with the JWKS key its kid names, its
    # iss and exp, and return its claims (verify_chute.py)
    overall = nras_claims(overall_token)
    assert overall["eat_nonce"] == nonce, "NRAS attested a different nonce"
    assert len(device_tokens) == len(evidence) == len(overall["submods"]), "a device has no result"
    for name, token in device_tokens.items():
        digest = hashlib.sha256(token.encode()).hexdigest()
        assert overall["submods"][name] == ["DIGEST", ["SHA-256", digest]], f"{name} token swapped"
        claims = nras_claims(token)
        assert claims["eat_nonce"] == nonce, f"{name} carries a different nonce"
        for chain in GPU_CERT_CHAINS if device == "gpu" else ():
            assert VALID_CHAIN.items() <= claims[chain].items(), f"{name}: {chain} is not valid"
    assert overall["x-nvidia-overall-att-result"] is True, "NVIDIA did not attest the evidence"


gpu_evidence = json.loads(instance_evidence["gpu_evidence_raw"])
nvidia_attest("gpu", gpu_evidence, expected_gpu_nonce)

switch_evidence = json.loads(instance_evidence.get("nvswitch_evidence_raw") or "[]")
if switch_evidence:
    nvidia_attest("switch", switch_evidence, expected_gpu_nonce)
```

When the result is `false`, the device tokens say why: `measres` is not `success`, and the failed checks are the claims set to `false`.

This verifies that:

- The GPUs are genuine NVIDIA hardware, isolated from the host.
- The evidence is bound to the same nonce + public key hash, ensuring consistency with the platform attestation.

Together with the count check in Step 5, this proves every GPU the chute uses is present and attested.

Then check the GPU models. Once NVIDIA attestation has passed, each GPU's report is authentic, and its `GPU_INFO` field names the GPU's chip as `(architecture, implementation)`, the IDs NVIDIA publishes in open-gpu-kernel-modules (`src/common/inc/swref/published/nv_arch.h`). Every chip must be that of a model in the matched measurement's `expected_gpus`. `gpu_chips` reads them from each report (the SPDM measurements response; `GPU_INFO` is opaque-data field 4, its first two little-endian 32-bit words) in either of NVIDIA's [two opaque-data layouts](https://docs.nvidia.com/attestation/specs/latest/opaque-data-format.html), and `GPU_CHIPS` maps each published model to its chip. Models sharing a chip (H100 and H200 are both GH100) are told apart by the measurements instead.

On VM image 1.6.0 or later, also require the NVSwitch evidence to cover exactly the switches the matched measurement's host class passes through (`nvswitch_count` in the published measurement; 0 for hardware without NVSwitches, where the evidence is `[]`). An entry without `nvswitch_count` cannot be checked and should be refused:

```python
if vm_version(entry) >= (1, 6, 0):
    assert entry.get("nvswitch_count") is not None, "measurement does not record its NVSwitches"
    assert len(switch_evidence) == entry["nvswitch_count"], (
        f"{len(switch_evidence)} NVSwitches attested, {entry['nvswitch_count']} expected"
    )
```

### Step 7: Verify Key Possession (X-Signature)

In [`verify_chute.py`](../tools/tee-verify/verify_chute.py): `verify_signature`.

When `signature` and `attested_body` are present (attestation proxy >= 0.2.0; require them from VM image 1.6.0), you can verify that the entity returning the attestation evidence holds the TLS private key corresponding to the certificate that is bound to the quote. `attested_body` is the chute's evidence response, `{"evidence": {"quote": ...}, "nonce": ...}`: check that it carries the quote you verified and your nonce, or the signature could be over some other response.

```python
import base64
import json
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives import hashes
from cryptography.exceptions import InvalidSignature

signature = instance_evidence.get("signature")
attested_body = instance_evidence.get("attested_body")

if signature and attested_body:
    cert = x509.load_der_x509_certificate(base64.b64decode(instance_evidence["certificate"]))
    pub_key = cert.public_key()
    sig_bytes = base64.b64decode(signature)
    body_bytes = base64.b64decode(attested_body)
    try:
        pub_key.verify(sig_bytes, body_bytes, padding.PKCS1v15(), hashes.SHA256())
    except InvalidSignature:
        raise ValueError(
            "Signature verification failed: response may not have come from the attested instance"
        )
    body = json.loads(body_bytes)
    assert base64.b64decode(body["evidence"]["quote"]) == base64.b64decode(
        instance_evidence["quote"]
    ), "the signed body carries a different quote"
    assert body["nonce"] == nonce, "the signed body carries a different nonce"
    print("Key possession verified: the attested key signed this quote for your nonce")
elif vm_version(entry) >= (1, 6, 0):
    raise ValueError("no signature: required from VM image 1.6.0")
else:
    print("Signature fields absent (attestation proxy < 0.2.0); key possession check skipped")
```

Together with the certificate check in Step 4a or 4b, which ties this certificate's public key to the quote, this step proves that the response carrying the quote you verified was signed by the holder of the private key attested in that quote. Without the certificate check the signature proves only that the response matches some certificate.

## Best Practices

### Verify each instance once

An instance generates its E2E key pair inside the TEE when it starts and keeps it until it stops. The key cannot change for the life of the instance. Once you have verified an instance's evidence, you know its key was generated by that instance inside the attested VM, and everything you encrypt to that key reaches only that instance. One VM can run several instances, each with its own key. Fetching the same instance's evidence again proves nothing new, so there is no need to re-verify it, on a schedule or otherwise.

What changes over time is which instances a chute runs: Chutes starts and stops them with demand. A verifier that serves traffic should:

- **Keep what it has verified:** each instance ID with the E2E public key that its evidence bound.
- **Verify only instances it has not seen.** `GET /e2e/instances/{chute_id}` returns up to five of a chute's instances with their keys, chosen at random on each request (every instance for an account with the `e2e_all_instances` role). Fetch evidence for a new instance ID with `GET /instances/{instance_id}/evidence`, not the whole chute's.
- **Encrypt only to a key it verified.** An instance ID that comes back with a different key than the one you verified is not the instance you verified: do not use the key, and verify it again before you do.
- **Do not read a missing instance as stopped.** The instance list is a random sample, and a temporarily disabled instance is left out, so an instance absent from one response may still be running. An instance is gone once it no longer appears in the chute evidence response (in `evidence`, `failed_instance_ids` or `excluded_instance_ids`) or single-instance evidence returns 404 for it.
- **Retry `failed_instance_ids` later.** These instances are running but their evidence could not be collected in time. Treat them as unverified until a later request succeeds.
- **Pass `include_amd=true`.** `excluded_instance_ids` lists AMD SEV-SNP instances a request without it left out; they serve the chute like any other instance.
- **Fetch the published reference values when you verify a new instance,** rather than pinning a copy. New VM images are published and old ones retired, and SEV-SNP minimums rise as AMD publishes security fixes.

Do not poll the evidence endpoints for instances you have already verified. Every evidence request makes the instance's VM produce a fresh quote and fresh GPU evidence, and the chute evidence endpoint serves each caller a given chute's evidence at most once a minute.

## Updating an Existing Verifier

With newer NVIDIA drivers, such as 595.112, GPUs sign their reports in a new layout, and NVIDIA judges these only in claims version 4.0. That version covers the reports of earlier drivers too, so one request fits every instance. A verifier that asks for an older version refuses every instance with such a driver. In a copy of `verify_chute.py`, the refusal reads `GPU attestation: FAILED (NRAS attested a different nonce for GPU-0)`.

| What to change | Before | Now | In [`verify_chute.py`](../tools/tee-verify/verify_chute.py) |
| --- | --- | --- | --- |
| Request to NVIDIA for GPUs | `/v3/attest/gpu`, `"claims_version": "2.0"` | `/v4/attest/gpu`, `"claims_version": "4.0"` | `NRAS_REQUESTS`, `nvidia_attest` |
| Certificate claims of each GPU | `x-nvidia-gpu-attestation-report-cert-chain-validated`, `x-nvidia-gpu-driver-rim-cert-validated` and `x-nvidia-gpu-vbios-rim-cert-validated` are `true` | Three objects with four values to check ([Step 6](#step-6-verify-nvidia-gpu-evidence)) | `GPU_CERT_CHAINS`, `VALID_CHAIN`, `invalid_chains`, `nvidia_attest` |
| Fields of the GPU report, if you read the GPU model from it | Type, size and value, from the first byte of the opaque data | If the opaque data starts with `NVDAOD`: type, value type, size and value, after a 12-byte header | `gpu_info` |

**In a copy of the script,** replace `gpu_info` and `nvidia_attest` with the current ones, together with the constants and the helper function directly above them. Nothing else is needed to verify these instances. The current script also waits up to 130 seconds for a chute's evidence (`EVIDENCE_TIMEOUT`).

The nonces, the `report_data` layouts and the request for NVSwitches stay the same. If you keep a copy of the published measurements or a list of the VM image versions you accept, add the new entries of [`GET /servers/tdx/measurements`](#tdx-measurements) when they appear. An evidence request that answers 429, 502 or 503 says nothing about the instance: ask again, after the time in `Retry-After` if there is one.

## Published Reference Values

Chutes publishes what an attested VM must match at these public, unauthenticated endpoints. They are Chutes' statement of what it has released; the measurements can be reproduced from source (see [Reproducing the Guest Image Measurements](reproducing-measurements.md)). Release candidates are never listed.

### Chute Image Digests

The image digest Chutes recorded for each version of each public chute that is current or still run by an instance. No authentication.

```
GET /chutes/image_digests?page=0&limit=1000
```

```json
{
  "total": 1,
  "page": 0,
  "limit": 1000,
  "items": [
    {
      "chute_id": "<chute-id>",
      "name": "<chute name>",
      "versions": [
        { "version": "<previous version>", "image_digest": "sha256:<64 hex characters>" },
        { "version": "<current version>", "image_digest": "sha256:<64 hex characters>" }
      ]
    }
  ]
}
```

One request covers every public chute (up to `limit`, at most 5000; page through `total` beyond that). Fetch it once per verification run and look chutes up in your copy: the response is cached for a minute (`Cache-Control: public, max-age=60`) and each client IP is rate limited, so fetching it per chute or per instance returns nothing newer and soon gets a 429.

`versions` lists the chute's current version and every version an instance still runs, oldest first. Compare an instance's bound digest with the one listed for its `version` from [`GET /e2e/instances`](#get-e2e-instances).

Private chutes are never listed. For a chute you can access (your own, one shared with you, or a public one), the current version's digest is on the chute itself as `image.digest`, with the version as `version`:

```
GET /chutes/{chute_id_or_name}
```

A chute gets a new version when its image is rebuilt, its chutes library is updated or its code changes. Instances keep the version they started with, and its digest stays listed until the last of them is replaced.

### TDX Measurements

```
GET /servers/tdx/measurements
```

One entry per accepted (VM image, measurement). `fingerprints` lists the host classes that measure that way; several when classes measure identically.

```json
[
  {
    "version": "1.5.0",
    "name": "8xh200",
    "expected_gpus": ["h200"],
    "gpu_count": 8,
    "fingerprints": ["<host class fingerprint>"],
    "mrtd": "<96 hex>",
    "rtmr0": "<96 hex>",
    "rtmr1": "<96 hex>",
    "rtmr2": "<96 hex>",
    "rtmr3": "<96 hex>"
  }
]
```

`rtmr3` is the value a running VM reports; evidence quotes are always taken from running VMs. (While a VM boots, before it has measured its runtime stack, RTMR3 is all zeros.)

### SEV-SNP Measurements

```
GET /servers/snp/measurements
```

The same fields, with the launch digest in place of the registers:

```json
[
  {
    "version": "1.6.0",
    "name": "1xh100-genoa",
    "expected_gpus": ["h100"],
    "gpu_count": 1,
    "fingerprints": ["<host class fingerprint>"],
    "measurement": "<96 hex>"
  }
]
```

### SEV-SNP Product Lines

```
GET /servers/snp/product_lines
```

What an SEV-SNP report must satisfy beyond its measurement, per AMD product line. Intel's verification library builds in Intel's root key and Intel decides what firmware is current; for AMD, Chutes sets both, and publishes them here:

```json
[
  {
    "product": "Genoa",
    "ark_fingerprint": "4C6598D19C18719C5DFD4A7D335F674E5BFE1D8F800CEA2CF270C10D103DB2F1",
    "variants": [
      {
        "variant": "Genoa",
        "cpuid_family": 25, "cpuid_model": 17, "cpuid_stepping": 1,
        "min_tcb": {"bootloader": 0, "tee": 0, "snp": 27, "microcode": 86}
      },
      {
        "variant": "Genoa-X",
        "cpuid_family": 25, "cpuid_model": 17, "cpuid_stepping": 2,
        "min_tcb": {"bootloader": 0, "tee": 0, "snp": 27, "microcode": 81}
      }
    ],
    "platform_info_bits": [5],
    "mitigation_vector_bits": [2]
  }
]
```


| Field                    | Description                                                                                                                                         |
| ------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------- |
| `ark_fingerprint`        | SHA-256 of the AMD Root Key certificate the report's key chain must end in. Pinned by Chutes, corroborated against sources other than AMD's KDS.    |
| `variants`               | The accepted CPU variants, identified by the report's CPUID fields. A report from any other variant or stepping is refused.                        |
| `variants[].min_tcb`     | The minimum firmware versions (TCB) accepted from that variant, following AMD's security bulletins.                                                 |
| `platform_info_bits`     | Bits that must be set in the report's `PLATFORM_INFO`: mitigations the TCB alone does not prove active.                                             |
| `mitigation_vector_bits` | Bits that must be set in both the report's launch and current mitigation vectors. Only version 5 reports carry these.                              |


### Host Profiles

```
GET /servers/tdx/host_profiles
```

The platform inputs each host class's measurement is built from, for both platforms (the path predates AMD support). Each entry's `tee_type` says which measurements endpoint its `fingerprint` joins to, through those entries' `fingerprints`. Regenerating the measurement from these inputs and comparing it with the published one makes every published measurement independently reproducible.

### Legacy TDX Measurements (deprecated)

```
GET /servers/tee/measurements
```

The TDX measurements in their original shape (`boot_rtmrs` / `runtime_rtmrs`). Deprecated in favour of `GET /servers/tdx/measurements`; once the date it changes format is announced, responses carry `Deprecation` and `Sunset` headers naming it.

## API Reference

### Get E2E Instances

Discover E2E-capable instances for a chute and retrieve their public keys and invocation nonces.

```
GET /e2e/instances/{chute_id}
```

**Path Parameters**


| Parameter  | Type   | Description |
| ---------- | ------ | ----------- |
| `chute_id` | string | Chute ID    |


**Authentication**

API key required.

**Nonce Usage**

Each call returns new single-use nonces, valid for 60 seconds. Use the nonces you already hold and fetch new ones only when they are used up or expired.

**Response**

```json
{
  "instances": [
    {
      "instance_id": "<instance-id>",
      "e2e_pubkey": "<base64-encoded ML-KEM 768 public key>",
      "config_id": "<launch-config-id>",
      "version": "<chute version>",
      "nonces": ["<nonce-token>", "..."]
    }
  ],
  "nonce_expires_in": 60,
  "nonce_expires_at": 1740000000
}
```


| Field                     | Type    | Description                                                                                               |
| ------------------------- | ------- | --------------------------------------------------------------------------------------------------------- |
| `instances`               | array   | Up to five E2E-capable instances with their public keys, chosen at random on each request (every instance for an account with the `e2e_all_instances` role). |
| `instances[].instance_id` | string  | Instance ID.                                                                                              |
| `instances[].e2e_pubkey`  | string  | Base64-encoded ML-KEM 768 public key for E2E encryption. This key is generated inside the TEE at startup. |
| `instances[].config_id`   | string  | The launch config the instance was started with. On VM image 1.6.0 or later the quote binds it ([Step 5b](#step-5b-verify-the-workload)). |
| `instances[].version`     | string  | The chute version the instance runs. Its image digest is the one [`GET /chutes/image_digests`](#chute-image-digests) lists for this version. |
| `instances[].nonces`      | array   | Single-use nonces for E2E invocation (not the same as attestation nonces).                                |
| `nonce_expires_in`        | integer | Seconds until the invocation nonces expire.                                                               |
| `nonce_expires_at`        | integer | Unix timestamp when the invocation nonces expire.                                                         |

Accounts with the `e2e_all_instances` role (routing partners) receive every E2E-capable instance instead of a random five, so they can send requests only to instances whose keys they have already verified and spread load across all of them. An instance's E2E key does not change while the instance runs: verify a new `instance_id` once (for example with [Get Evidence for a Single Instance](#get-evidence-for-a-single-instance)) and keep the result while the instance exists.


---

### Get Evidence for a Chute (All Instances)

Retrieves TEE evidence for every running instance of a chute in a single call.

```
GET /chutes/{chute_id_or_name}/evidence?nonce={nonce}&include_amd=true
```

**Path Parameters**


| Parameter          | Type   | Description             |
| ------------------ | ------ | ----------------------- |
| `chute_id_or_name` | string | Chute ID (UUID) or name |


**Query Parameters**


| Parameter     | Type    | Required | Description                                                                                                  |
| ------------- | ------- | -------- | ------------------------------------------------------------------------------------------------------------ |
| `nonce`       | string  | Yes      | 64 hex characters (32 bytes). Must be cryptographically random.                                              |
| `include_amd` | boolean | No       | Include AMD SEV-SNP instances. Defaults to `false`; the default changes to `true` on a date announced in advance. Set it to `true` once your verifier handles `tee_type: "snp"`. |


**Authentication**

An API key is required unless the chute is public. For public chutes, no authentication is needed.

**Rate Limit**

30 requests per minute per account (all of an account's API keys share it), or per client IP when unauthenticated, shared between the chute and single-instance evidence endpoints, within a ceiling of 300 per minute across all callers. In addition, each account (or client IP) can fetch a given chute's evidence at most once every 60 seconds. Evidence only needs fetching when verifying instances: an attested instance stays bound to its e2ee key, so there is no need to poll. Requests rejected with a 4xx before evidence is collected (for example, a malformed nonce) do not count toward this, but refused requests still count toward a cap of 300 per minute per account (or client IP).

**Response**

```json
{
  "evidence": [
    {
      "tee_type": "tdx",
      "quote": "<base64-encoded TDX quote or SEV-SNP report>",
      "gpu_evidence": [
        { "...per-GPU attestation fields..." }
      ],
      "workload": {
        "image_digest": "sha256:<64 hex characters>",
        "chute_id": "<chute-id>",
        "config_id": "<launch-config-id>"
      },
      "gpu_evidence_raw": "<the GPU evidence as returned, JSON>",
      "nvswitch_evidence_raw": "<the NVSwitch evidence as returned, JSON>",
      "instance_id": "<instance-id>",
      "certificate": "<base64-encoded DER certificate>",
      "signature": "<base64-encoded RSA signature>",
      "attested_body": "<base64-encoded raw attestation proxy response bytes>"
    }
  ],
  "failed_instance_ids": ["<instance-id>"],
  "excluded_instance_ids": ["<instance-id>"]
}
```


| Field                        | Type   | Description                                                                                                                    |
| ---------------------------- | ------ | ------------------------------------------------------------------------------------------------------------------------------ |
| `evidence`                   | array  | List of `TeeInstanceEvidence` objects, one per running instance.                                                               |
| `evidence[].tee_type`        | string | `tdx` or `snp`: the platform that produced `quote`, and so how to verify it.                                                   |
| `evidence[].quote`           | string | Base64-encoded Intel TDX quote (`tdx`) or AMD SEV-SNP attestation report (`snp`) for this instance.                            |
| `evidence[].gpu_evidence`    | array  | List of per-GPU evidence dicts. Each dict contains the GPU's attestation evidence with base64-encoded fields where applicable. Legacy: it will become the string `gpu_evidence_raw` carries; read `gpu_evidence_raw` instead. |
| `evidence[].workload`        | object | *(Optional)* Present, with `image_digest`, `chute_id` and `config_id`, when the quote binds the instance's workload (VM image 1.6.0 or later); `null` otherwise. It decides the `report_data` layout. |
| `evidence[].gpu_evidence_raw` | string | The GPU evidence exactly as the VM returned it (JSON); `gpu_evidence` is the same evidence parsed. Hashed into `report_data` when `workload` is present. |
| `evidence[].nvswitch_evidence_raw` | string | *(VM image 1.6.0 or later)* The NVSwitch evidence exactly as the VM returned it (JSON; `[]` on a host without NVSwitches). Hashed into `report_data`. |
| `evidence[].instance_id`     | string | The instance ID this evidence belongs to.                                                                                      |
| `evidence[].certificate`     | string | Base64-encoded DER format TLS certificate from the server.                                                                     |
| `evidence[].signature`       | string | *(Optional)* Base64-encoded RSA-PKCS1v15-SHA256 signature of `attested_body`, signed with the host TLS private key. Present on attestation proxy >= 0.2.0. |
| `evidence[].attested_body`   | string | *(Optional)* Base64-encoded raw response body from the attestation proxy — the exact bytes covered by `signature`. Present when `signature` is present. |
| `failed_instance_ids`        | array  | Instance IDs where evidence retrieval failed (instances exist but the fetch encountered a transient error, or was not collected in time: each collection has 30 seconds, a server that times out is not asked for its remaining instances, and the request stops after 120 seconds). |
| `excluded_instance_ids`      | array  | AMD SEV-SNP instances left out because the request did not include them (`include_amd`). They exist and serve the chute.       |

Once the date the default changes is announced, a response whose `excluded_instance_ids` is non-empty carries `Deprecation` and `Sunset` headers naming it.

**Error Responses**


| Status | Description                                                                           |
| ------ | ------------------------------------------------------------------------------------- |
| 400    | Invalid nonce format (must be exactly 64 hex characters) or chute is not TEE-enabled. |
| 404    | Chute not found or you do not have access.                                            |
| 429    | Rate limit exceeded, or this chute's evidence was already fetched in the last 60 seconds. The `Retry-After` header says when to retry. |
| 502    | Attestation service unavailable. The attestation proxy could not be reached.          |


---

### Get Evidence for a Single Instance

Retrieves TEE evidence for one specific instance.

```
GET /instances/{instance_id}/evidence?nonce={nonce}&include_amd=true
```

**Path Parameters**


| Parameter     | Type   | Description |
| ------------- | ------ | ----------- |
| `instance_id` | string | Instance ID |


**Query Parameters**


| Parameter     | Type    | Required | Description                                                                                                  |
| ------------- | ------- | -------- | ------------------------------------------------------------------------------------------------------------ |
| `nonce`       | string  | Yes      | 64 hex characters (32 bytes). Must be cryptographically random.                                              |
| `include_amd` | boolean | No       | Return AMD SEV-SNP instances' evidence. Defaults to `false`; the default changes to `true` on a date announced in advance.       |


**Authentication**

API key required. You must own the chute, have it shared with you, or the chute must be public.

**Rate Limit**

30 requests per minute per account (all of an account's API keys share it), shared with the chute evidence endpoint, within a ceiling of 300 per minute across all callers. Requests rejected with a 4xx before evidence is collected (for example, a malformed nonce or an unknown instance) do not count toward this, but refused requests still count toward a cap of 300 per minute per account.

**Response**

```json
{
  "tee_type": "tdx",
  "quote": "<base64-encoded TDX quote or SEV-SNP report>",
  "gpu_evidence": [
    { "...per-GPU attestation fields..." }
  ],
  "workload": {
    "image_digest": "sha256:<64 hex characters>",
    "chute_id": "<chute-id>",
    "config_id": "<launch-config-id>"
  },
  "gpu_evidence_raw": "<the GPU evidence as returned, JSON>",
  "nvswitch_evidence_raw": "<the NVSwitch evidence as returned, JSON>",
  "instance_id": "<instance-id>",
  "certificate": "<base64-encoded DER certificate>",
  "signature": "<base64-encoded RSA signature>",
  "attested_body": "<base64-encoded raw attestation proxy response bytes>"
}
```


| Field            | Type   | Description                                                                                                                                                 |
| ---------------- | ------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `tee_type`       | string | `tdx` or `snp`: the platform that produced `quote`.                                                                                                         |
| `quote`          | string | Base64-encoded Intel TDX quote or AMD SEV-SNP attestation report.                                                                                           |
| `gpu_evidence`   | array  | List of per-GPU evidence dicts with base64-encoded fields where applicable. Legacy: it will become the string `gpu_evidence_raw` carries; read `gpu_evidence_raw` instead. |
| `workload`       | object | *(Optional)* Present, with `image_digest`, `chute_id` and `config_id`, when the quote binds the instance's workload (VM image 1.6.0 or later); `null` otherwise. It decides the `report_data` layout. |
| `gpu_evidence_raw` | string | The GPU evidence exactly as the VM returned it (JSON); `gpu_evidence` is the same evidence parsed. Hashed into `report_data` when `workload` is present. |
| `nvswitch_evidence_raw` | string | *(VM image 1.6.0 or later)* The NVSwitch evidence exactly as the VM returned it (JSON; `[]` on a host without NVSwitches). Hashed into `report_data`. |
| `instance_id`    | string | The instance ID.                                                                                                                                            |
| `certificate`    | string | Base64-encoded DER format TLS certificate from the server.                                                                                                  |
| `signature`      | string | *(Optional)* Base64-encoded RSA-PKCS1v15-SHA256 signature of `attested_body`, signed with the host TLS private key. Present on attestation proxy >= 0.2.0. |
| `attested_body`  | string | *(Optional)* Base64-encoded raw response body from the attestation proxy — the exact bytes covered by `signature`. Present when `signature` is present.     |


**Error Responses**


| Status | Description                                                                                     |
| ------ | ----------------------------------------------------------------------------------------------- |
| 400    | Invalid nonce format, chute is not TEE-enabled, or instance requires `chutes_version >= 0.6.0`. |
| 404    | Instance not found.                                                                             |
| 403    | You do not have access to this instance.                                                        |
| 409    | The instance runs on AMD SEV-SNP and `include_amd` is false. Once the date the default changes is announced, carries `Deprecation` and `Sunset` headers naming it. |
| 429    | Rate limit exceeded.                                                                            |
| 502    | Attestation service unavailable. The attestation proxy could not be reached.                    |


## End-to-End Encryption (E2E)

Chutes supports end-to-end client-side encryption where prompts and responses are encrypted directly between the client and a specific GPU instance. No intermediary -- not the Chutes API, not the load balancers, not the miner -- can see the plaintext.

### How E2E Works

1. **Instance discovery** -- `GET /e2e/instances/{chute_id}` returns up to five E2E-capable instances, chosen at random (every instance for an account with the `e2e_all_instances` role), with their ML-KEM 768 public keys, launch config IDs and single-use invocation nonces.
2. **Attestation** -- The caller verifies the instance's TEE evidence (as described above). The E2E public key is cryptographically bound to the attestation via `SHA256(nonce + e2e_pubkey)` in `report_data`, proving the key was generated inside the TEE.
3. **Client-side encryption** -- The caller encrypts the request using the instance's ML-KEM 768 public key. Only the instance can decrypt it.
4. **Opaque relay** -- The Chutes API relays the encrypted blob. It only sees ciphertext.
5. **Instance-side decryption** -- The instance decrypts with its ephemeral private key (generated at startup inside the TEE), processes the request, and encrypts the response back.

### Post-Quantum Key Exchange

Each instance generates an ML-KEM 768 keypair at startup -- a NIST-standardized post-quantum key encapsulation mechanism. Even future quantum computers cannot retroactively decrypt captured traffic.

### Why Attestation Matters for E2E

Without attestation, a man-in-the-middle could substitute their own public key for the instance's real key. By verifying that `SHA256(nonce + e2e_pubkey)` is bound into the quote's `report_data` (directly, or with the workload on VM image 1.6.0 or later), the caller confirms the public key was generated inside the attested TEE. This closes the loop: the caller knows they are encrypting to a key that only the genuine TEE instance holds the private key for.

### Client Library

The [chutes-e2ee-transport](https://github.com/chutesai/chutes-e2ee-transport) package provides an OpenAI-compatible client plugin. Drop it in and your existing code gains full E2E encryption with no changes beyond initialization. Alternatively, [e2ee-proxy](https://github.com/chutesai/e2ee-proxy) offers a simple proxy-based option for E2E encryption.


## Dependencies

The Python packages independent verification needs, pinned to the versions the script is tested with in [`tools/tee-verify/requirements.txt`](../tools/tee-verify/requirements.txt):


| Package              | Purpose                                                                                                           |
| -------------------- | ----------------------------------------------------------------------------------------------------------------- |
| `dcap-qvl`           | Intel TDX DCAP quote verification. Validates quote signatures against Intel's Provisioning Certification Service. |
| `cryptography`       | AMD SEV-SNP key chain, CRL and report signature verification (Step 4b), NRAS token signatures (Step 6), and the key-possession proof (Step 7). |
| `requests`           | Fetching evidence, published reference values and AMD KDS certificates, and calling NVIDIA's attestation service (NRAS). |


Install them in a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```
