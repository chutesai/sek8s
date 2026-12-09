"""Tests for guest-tools/scripts/sign-runtime-images.sh, driven with stub crane/cosign."""

import re

import pytest
from conftest import REPO

SCRIPT = "guest-tools/scripts/sign-runtime-images.sh"

DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
LIST = (
    "# comment\n\n"
    f"docker.io/rancher/local-path-provisioner:v0.0.35@{DIGEST_A}\n"
    f"nvcr.io/nvidia/k8s/dcgm-exporter:4.5.3@{DIGEST_B}  # trailing comment\n"
)

# `crane digest <ref>` answers from CRANE_<name>; cosign records its repository and arguments.
STUB_CRANE = """
echo "crane $*" >> "$TOOL_RECORD"
[ "$1" = "digest" ] || exit 0
[ -n "${CRANE_FAIL:-}" ] && exit 1
case "$2" in
  *local-path-provisioner*) echo "${CRANE_FIRST:-sha256:%s}" ;;
  *) echo "sha256:%s" ;;
esac
""" % (
    "a" * 64,
    "b" * 64,
)
STUB_COSIGN = 'echo "cosign[${COSIGN_REPOSITORY:-}] $*" >> "$TOOL_RECORD"\n'
STUB_COSIGN += (
    'echo "password=${COSIGN_PASSWORD-unset}" >> "$PASSWORD_RECORD"\nexit 0\n'
)


def _setup(shell, list_text=LIST, **extra):
    images = shell.tmp / "images"
    images.mkdir(exist_ok=True)
    (images / "1.6.0.txt").write_text(list_text)
    record = shell.tmp / "tools.txt"
    record.write_text("")
    (shell.tmp / "passwords.txt").write_text("")
    shell.stub("crane", STUB_CRANE)
    shell.stub("cosign", STUB_COSIGN)
    env = {
        "RUNTIME_IMAGES_DIR": str(images),
        "SIGNATURE_REPOSITORY": "sigs.example.test/signatures",
        "COSIGN_PRIVATE_KEY": "/keys/cosign.key",
        "TOOL_RECORD": str(record),
        "PASSWORD_RECORD": str(shell.tmp / "passwords.txt"),
        "COSIGN_PASSWORD": "key-password",
        **extra,
    }
    return record, env


def test_every_tag_is_resolved_then_each_digest_is_signed_into_the_repository(shell):
    record, env = _setup(shell)
    result = shell.run(SCRIPT, env=env)
    assert result.returncode == 0, result.stderr
    assert record.read_text().splitlines() == [
        "crane digest docker.io/rancher/local-path-provisioner:v0.0.35",
        "crane digest nvcr.io/nvidia/k8s/dcgm-exporter:4.5.3",
        "cosign[sigs.example.test/signatures] sign --yes --key /keys/cosign.key"
        f" -a org=chutes.ai docker.io/rancher/local-path-provisioner@{DIGEST_A}",
        "cosign[sigs.example.test/signatures] sign --yes --key /keys/cosign.key"
        f" -a org=chutes.ai nvcr.io/nvidia/k8s/dcgm-exporter@{DIGEST_B}",
    ]
    assert "2 images processed" in result.stdout


def test_no_image_is_copied(shell):
    record, env = _setup(shell)
    shell.run(SCRIPT, env=env)
    assert "crane copy" not in record.read_text()


def test_dry_run_resolves_tags_and_signs_nothing(shell):
    record, env = _setup(shell, DRY_RUN="1", COSIGN_PRIVATE_KEY="")
    result = shell.run(SCRIPT, env=env)
    assert result.returncode == 0, result.stderr
    assert "cosign" not in record.read_text()
    assert record.read_text().count("crane digest") == 2
    assert (
        f"docker.io/rancher/local-path-provisioner:v0.0.35 = {DIGEST_A} -> sigs.example.test"
        in result.stdout
    )


def test_a_tag_that_moved_stops_before_any_signature(shell):
    moved = "sha256:" + "c" * 64
    record, env = _setup(shell, CRANE_FIRST=moved)
    result = shell.run(SCRIPT, env=env)
    assert result.returncode == 1
    assert (
        f"docker.io/rancher/local-path-provisioner:v0.0.35 resolves to {moved}, "
        f"not the recorded {DIGEST_A}" in result.stderr
    )
    assert "nothing was signed" in result.stderr
    assert "cosign" not in record.read_text()


def test_dry_run_also_stops_on_a_moved_tag(shell):
    record, env = _setup(
        shell, DRY_RUN="1", COSIGN_PRIVATE_KEY="", CRANE_FIRST="sha256:" + "c" * 64
    )
    result = shell.run(SCRIPT, env=env)
    assert result.returncode == 1
    assert "resolves to" in result.stderr


def test_a_reply_that_is_not_a_digest_stops_before_any_signature(shell):
    record, env = _setup(shell, CRANE_FIRST="not-a-digest")
    result = shell.run(SCRIPT, env=env)
    assert result.returncode == 1
    assert "unexpected digest" in result.stderr
    assert "cosign" not in record.read_text()


def test_an_unresolvable_tag_stops_before_any_signature(shell):
    record, env = _setup(shell, CRANE_FAIL="1")
    result = shell.run(SCRIPT, env=env)
    assert result.returncode == 1
    assert "cannot resolve" in result.stderr
    assert "cosign" not in record.read_text()


@pytest.mark.parametrize(
    "entry",
    [
        "docker.io/rancher/klipper-lb:v0.4.13",
        f"docker.io/rancher/klipper-lb@{DIGEST_A}",
        "docker.io/rancher/klipper-lb:v0.4.13@sha256:abc",
    ],
    ids=["no-digest", "no-tag", "short-digest"],
)
def test_malformed_entry_stops_before_any_lookup(shell, entry):
    record, env = _setup(shell, LIST + entry + "\n")
    result = shell.run(SCRIPT, env=env)
    assert result.returncode == 1
    assert "malformed entry" in result.stderr
    assert record.read_text() == ""


def test_missing_signature_repository_is_refused(shell):
    _, env = _setup(shell, SIGNATURE_REPOSITORY="")
    result = shell.run(SCRIPT, env=env)
    assert result.returncode == 1
    assert "SIGNATURE_REPOSITORY is required" in result.stderr


def test_missing_signing_key_is_refused(shell):
    record, env = _setup(shell, COSIGN_PRIVATE_KEY="")
    result = shell.run(SCRIPT, env=env)
    assert result.returncode == 1
    assert "COSIGN_PRIVATE_KEY is required" in result.stderr
    assert record.read_text() == ""


def test_every_signature_uses_the_password_given_once(shell):
    _, env = _setup(shell)
    result = shell.run(SCRIPT, env=env)
    assert result.returncode == 0, result.stderr
    passwords = (shell.tmp / "passwords.txt").read_text().splitlines()
    assert passwords == ["password=key-password"] * 2


def test_an_empty_password_is_passed_on_without_asking(shell):
    _, env = _setup(shell, COSIGN_PASSWORD="")
    result = shell.run(SCRIPT, env=env)
    assert result.returncode == 0, result.stderr
    assert (shell.tmp / "passwords.txt").read_text().splitlines() == ["password="] * 2


def test_without_a_password_or_a_terminal_nothing_is_signed(shell):
    record, env = _setup(shell)
    env["COSIGN_PASSWORD"] = None
    result = shell.run(SCRIPT, env=env)
    assert result.returncode == 1
    assert "COSIGN_PASSWORD is required" in result.stderr
    assert record.read_text() == ""


def test_dry_run_does_not_ask_for_a_password(shell):
    record, env = _setup(shell, DRY_RUN="1", COSIGN_PRIVATE_KEY="")
    env["COSIGN_PASSWORD"] = None
    result = shell.run(SCRIPT, env=env)
    assert result.returncode == 0, result.stderr
    assert "cosign" not in record.read_text()


def test_empty_list_is_refused(shell):
    _, env = _setup(shell, "# nothing\n")
    result = shell.run(SCRIPT, env=env)
    assert result.returncode == 1
    assert "no entries" in result.stderr


def test_every_version_list_is_signed_and_a_shared_entry_once(shell):
    record, env = _setup(shell)
    later = f"docker.io/rancher/local-path-provisioner:v0.0.35@{DIGEST_A}\n"
    (shell.tmp / "images" / "1.7.0.txt").write_text(later)
    result = shell.run(SCRIPT, env=env)
    assert result.returncode == 0, result.stderr
    signs = [c for c in record.read_text().splitlines() if " sign " in c]
    assert len(signs) == 2
    assert "2 images processed" in result.stdout


@pytest.mark.parametrize(
    "path",
    sorted((REPO / "ansible/guest/runtime-images").glob("*.txt")),
    ids=lambda p: p.name,
)
def test_repository_list_is_well_formed(path):
    entry = re.compile(r"^[^/\s]+/[^:@\s]+:[^:@\s]+@sha256:[0-9a-f]{64}$")
    lines = [
        line.strip()
        for line in path.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    ]
    assert lines and all(entry.match(line) for line in lines)
    assert len(lines) == len(set(lines))
