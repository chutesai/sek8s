"""Tests for guest-tools/scripts/revoke-runtime-image-signatures.sh.

The image list lives in a throwaway git repository with a release tag and later edits; cosign is
a stub that records each call.
"""

import subprocess

import pytest

SCRIPT = "guest-tools/scripts/revoke-runtime-image-signatures.sh"
SIGS = "sigs.example.test/signatures"


def _digest(c):
    return "sha256:" + c * 64


A, B, C, D, E = (_digest(c) for c in "abcde")
COREDNS = "docker.io/rancher/mirrored-coredns-coredns"
EXPORTER = "nvcr.io/nvidia/k8s/dcgm-exporter"

STUB_COSIGN = """
echo "cosign[${COSIGN_REPOSITORY:-}] $*" >> "$TOOL_RECORD"
case "$*" in *"${COSIGN_FAIL_ON:-none}"*) exit 1 ;; esac
"""


def _git(repo, *args):
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        env={
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.test",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.test",
            "HOME": str(repo),
        },
    )


@pytest.fixture
def revoke(shell):
    """A list with this history: A,B (tagged release) -> C,B -> working tree D,B."""
    repo = shell.tmp / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    lst = repo / "runtime-images.txt"

    def commit(entries, tag=None):
        lst.write_text("# images\n" + "".join(f"{e}\n" for e in entries))
        _git(repo, "add", "runtime-images.txt")
        _git(repo, "commit", "-q", "-m", "list")
        if tag:
            _git(repo, "tag", tag)

    commit([f"{COREDNS}:1.14@{A}", f"{EXPORTER}:4.5@{B}"], tag="v1.5.0")
    commit([f"{COREDNS}:1.15@{C}", f"{EXPORTER}:4.5@{B}  # same"])
    lst.write_text(f"{COREDNS}:1.16@{D}\n{EXPORTER}:4.5@{B}\n")

    record = shell.tmp / "tools.txt"
    record.write_text("")
    shell.stub("cosign", STUB_COSIGN)

    def _run(**env):
        result = shell.run(
            SCRIPT,
            env={
                "RUNTIME_IMAGES_LIST": str(lst),
                "SIGNATURE_REPOSITORY": SIGS,
                "TOOL_RECORD": str(record),
                "APPLY": "1",
                **env,
            },
            require=("bash", "git"),
        )
        return result, record.read_text().splitlines()

    _run.tmp = shell.tmp
    return _run


def _clean(ref):
    return f"cosign[{SIGS}] clean --type signature --force {ref}"


def test_digests_no_longer_listed_have_their_signatures_removed(revoke):
    result, calls = revoke()

    assert result.returncode == 0, result.stderr
    assert calls == [_clean(f"{COREDNS}@{A}"), _clean(f"{COREDNS}@{C}")]


def test_a_kept_release_keeps_its_digests_signed(revoke):
    result, calls = revoke(KEEP_REFS="v1.5.0")

    assert result.returncode == 0, result.stderr
    assert calls == [_clean(f"{COREDNS}@{C}")]


def test_an_unknown_keep_ref_removes_nothing(revoke):
    result, calls = revoke(KEEP_REFS="v9.9.9")

    assert result.returncode != 0
    assert "v9.9.9" in result.stderr
    assert calls == []


def test_without_apply_only_the_plan_is_printed(revoke):
    result, calls = revoke(APPLY=None)

    assert result.returncode == 0, result.stderr
    assert calls == []
    assert f"remove signature: {COREDNS}@{A}" in result.stdout
    assert "nothing removed" in result.stdout


def test_extra_digests_are_removed_unless_kept(revoke):
    extra = revoke.tmp / "extra.txt"
    extra.write_text(f"# signed from a tag-only entry\n{COREDNS}@{E}\n{EXPORTER}@{B}\n")

    result, calls = revoke(EXTRA_REVOKE=str(extra), KEEP_REFS="v1.5.0")

    assert result.returncode == 0, result.stderr
    assert calls == [_clean(f"{COREDNS}@{C}"), _clean(f"{COREDNS}@{E}")]


def test_a_malformed_extra_entry_removes_nothing(revoke):
    extra = revoke.tmp / "extra.txt"
    extra.write_text(f"{COREDNS}:1.13\n")

    result, calls = revoke(EXTRA_REVOKE=str(extra))

    assert result.returncode != 0
    assert calls == []


def test_a_failed_removal_is_reported_and_the_rest_still_run(revoke):
    result, calls = revoke(COSIGN_FAIL_ON=A)

    assert result.returncode != 0
    assert f"could not remove the signature of {COREDNS}@{A}" in result.stderr
    assert calls == [_clean(f"{COREDNS}@{A}"), _clean(f"{COREDNS}@{C}")]
