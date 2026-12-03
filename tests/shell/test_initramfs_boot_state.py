"""Initramfs-only boot state is cleared before the real root takes over.

The provision nonce file is removed once the /provision call returns, whatever the outcome,
and the storage and VM TLS cleanup handlers remove it as well.
"""

import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
INITRAMFS = REPO / "ansible/guest/roles/prepare-boot-image/files/initramfs"
COMMON = INITRAMFS / "init-bottom-common"
SETUP_STORAGE = INITRAMFS / "setup_storage"
SETUP_VM_TLS = REPO / "ansible/guest/roles/vm-tls/files/initramfs/setup_vm_tls"
NONCE_PATH = "/run/chutes/luks-quote-nonce"

_STUBS = """
log_success_msg() { :; }; log_failure_msg() { echo "FAIL: $*" >&2; }
log_begin_msg() { :; }; log_end_msg() { :; }
"""


@pytest.fixture
def provision(tmp_path):
    """Run provision_request from init-bottom-common with the TEE, signer and API stubbed."""
    common = tmp_path / "init-bottom-common"
    common.write_text(COMMON.read_text().replace(". /scripts/", f". {INITRAMFS}/"))
    nonce = tmp_path / "luks-quote-nonce"
    cert_hash = tmp_path / "cert-hash"
    response = tmp_path / "response"

    def _run(http_code="200", evidence_rc=0, write_nonce=True, write_cert_hash=True):
        if write_nonce:
            nonce.write_text("a" * 64)
        if write_cert_hash:
            cert_hash.write_text("b" * 64)
        script = f"""
{_STUBS}
. {common}
QUOTE_NONCE_FILE={nonce}
PROVISION_RESPONSE={response}
TDX_BASE_URL=https://api.invalid
VM_NAME=vm; HOTKEY=hk
generate_evidence() {{ QUOTE_B64=cXVvdGU=; return {evidence_rc}; }}
hotkey_sign() {{ echo sig; }}
cat() {{ if [ "$1" = /run/chutes/cert-hash ]; then command cat {cert_hash}; else command cat "$@"; fi; }}
curl() {{ printf '%s' {http_code}; }}
provision_request '"storage"'
"""
        result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
        return result, nonce

    return _run


def test_nonce_file_is_removed_after_a_successful_provision(provision):
    result, nonce = provision(http_code="200")

    assert result.returncode == 0, result.stderr
    assert not nonce.exists()


def test_nonce_file_is_removed_when_the_api_refuses_the_call(provision):
    result, nonce = provision(http_code="403")

    assert result.returncode == 1
    assert not nonce.exists()


def test_nonce_file_is_removed_when_evidence_generation_fails(provision):
    result, nonce = provision(evidence_rc=1)

    assert result.returncode == 1
    assert not nonce.exists()


def test_nonce_file_is_removed_when_the_cert_hash_is_missing(provision):
    result, nonce = provision(write_cert_hash=False)

    assert result.returncode == 1
    assert not nonce.exists()


def test_missing_nonce_file_still_fails_the_call(provision):
    result, nonce = provision(write_nonce=False)

    assert result.returncode == 1
    assert "luks-quote-nonce not found" in result.stderr


def _function_body(path: Path, name: str) -> str:
    lines = path.read_text().splitlines()
    start = lines.index(f"{name}() {{")
    end = next(i for i in range(start, len(lines)) if lines[i] == "}")
    return "\n".join(lines[start:end])


@pytest.mark.parametrize(
    "script, handler",
    [(SETUP_STORAGE, "clear_sensitive_data"), (SETUP_VM_TLS, "cleanup")],
)
def test_exit_handlers_remove_the_nonce_file(script, handler):
    assert NONCE_PATH in _function_body(script, handler)
    assert f"trap {handler} EXIT INT TERM" in script.read_text()


def test_vm_tls_exit_handler_removes_the_vm_root_ca_key():
    assert '"${CA_DIR}/ca.key"' in _function_body(SETUP_VM_TLS, "cleanup")
