"""Tests for guest-tools/scripts/revoke-runtime-image-signatures.sh.

gcloud, crane and curl are stubs serving a fake signature store: gcloud lists its manifests and
records deletions, crane serves each manifest, curl serves the referrers left after deletion.
"""

import json

import pytest

SCRIPT = "guest-tools/scripts/revoke-runtime-image-signatures.sh"
STORE = "us-central1-docker.pkg.dev/project/cvm-images/signatures"
BUNDLE = "application/vnd.dev.sigstore.bundle.v0.3+json"


def _digest(c):
    return "sha256:" + c * 64


# Image digests: A and B are listed for 1.6.0, C only for 1.7.0, D for no version.
A, B, C, D = (_digest(c) for c in "abcd")
# Signature manifests, named for the image they sign.
SIG_A, SIG_B, SIG_C, SIG_D1, SIG_D2, OTHER = (_digest(c) for c in "123456")

STUB_GCLOUD = """
case "$*" in
"artifacts docker images list"*) cat "$STORE_DIR/list.json" ;;
"auth print-access-token") echo token ;;
"artifacts docker images delete"*)
    echo "delete $5" >> "$STORE_DIR/deleted.txt"
    case "$5" in *"${DELETE_FAIL:-none}"*) exit 1 ;; esac ;;
esac
"""

STUB_CRANE = """
[ "$1" = manifest ] && cat "$STORE_DIR/manifests/${2##*@}.json"
"""

STUB_CURL = (
    """
if [ -n "${STILL_SERVED:-}" ]; then
    echo '{"manifests":[{"artifactType":"%s"}]}'
else
    echo '{"manifests":null}'
fi
"""
    % BUNDLE
)


def _manifest(subject, artifact_type=BUNDLE):
    return {"artifactType": artifact_type, "subject": {"digest": subject}}


@pytest.fixture
def revoke(shell):
    lists = shell.tmp / "runtime-images"
    lists.mkdir()
    (lists / "1.6.0.txt").write_text(
        "# images\n"
        f"docker.io/rancher/mirrored-coredns-coredns:1.15@{A}\n"
        f"nvcr.io/nvidia/k8s/dcgm-exporter:4.5@{B}  # comment\n"
    )
    (lists / "1.7.0.txt").write_text(
        f"docker.io/rancher/mirrored-coredns-coredns:1.16@{C}\n"
    )

    store = shell.tmp / "store"
    (store / "manifests").mkdir(parents=True)
    contents = {
        SIG_A: _manifest(A),
        SIG_B: _manifest(B),
        SIG_C: _manifest(C),
        SIG_D1: _manifest(D),
        SIG_D2: _manifest(D),
        OTHER: _manifest(D, artifact_type="application/vnd.oci.image.index.v1+json"),
    }
    for digest, body in contents.items():
        (store / "manifests" / f"{digest}.json").write_text(json.dumps(body))
    (store / "list.json").write_text(json.dumps([{"version": d} for d in contents]))
    (store / "deleted.txt").write_text("")

    shell.stub("gcloud", STUB_GCLOUD)
    shell.stub("crane", STUB_CRANE)
    shell.stub("curl", STUB_CURL)

    def _run(**env):
        result = shell.run(
            SCRIPT,
            env={
                "RUNTIME_IMAGES_DIR": str(lists),
                "SIGNATURE_REPOSITORY": STORE,
                "STORE_DIR": str(store),
                "APPLY": "1",
                **env,
            },
            require=("bash", "jq"),
        )
        return result, (store / "deleted.txt").read_text().splitlines()

    _run.lists = lists
    return _run


def _delete(manifest):
    return f"delete {STORE}@{manifest}"


def test_signatures_of_unlisted_digests_are_deleted(revoke):
    result, deleted = revoke()

    assert result.returncode == 0, result.stderr
    assert deleted == [_delete(SIG_D1), _delete(SIG_D2)]
    assert "2 signatures to remove, 3 kept" in result.stdout


def test_deleting_a_version_list_retires_the_digests_only_it_listed(revoke):
    (revoke.lists / "1.7.0.txt").unlink()

    result, deleted = revoke()

    assert result.returncode == 0, result.stderr
    assert deleted == [_delete(SIG_C), _delete(SIG_D1), _delete(SIG_D2)]


def test_a_manifest_that_is_not_a_bundle_is_left_alone(revoke):
    result, deleted = revoke()

    assert _delete(OTHER) not in deleted
    assert f"skip {OTHER}: not a signature bundle" in result.stdout


def test_without_apply_only_the_plan_is_printed(revoke):
    result, deleted = revoke(APPLY=None)

    assert result.returncode == 0, result.stderr
    assert deleted == []
    assert f"remove signature {SIG_D1} of {D}" in result.stdout
    assert "nothing removed" in result.stdout


def test_a_signature_still_served_fails_the_run(revoke):
    result, deleted = revoke(STILL_SERVED="1")

    assert result.returncode != 0
    assert f"{D} still has signatures served" in result.stderr
    assert deleted == [_delete(SIG_D1), _delete(SIG_D2)]


def test_a_failed_delete_is_reported_and_the_rest_still_run(revoke):
    result, deleted = revoke(DELETE_FAIL=SIG_D1)

    assert result.returncode != 0
    assert f"could not delete {SIG_D1}" in result.stderr
    assert deleted == [_delete(SIG_D1), _delete(SIG_D2)]


def test_empty_lists_remove_nothing(revoke):
    for path in revoke.lists.glob("*.txt"):
        path.write_text("# nothing\n")

    result, deleted = revoke()

    assert result.returncode != 0
    assert "refusing to remove every signature" in result.stderr
    assert deleted == []


def test_a_malformed_entry_removes_nothing(revoke):
    (revoke.lists / "1.7.0.txt").write_text("docker.io/rancher/coredns:1.16\n")

    result, deleted = revoke()

    assert result.returncode != 0
    assert "malformed entry" in result.stderr
    assert deleted == []


def test_a_listing_failure_removes_nothing(revoke, shell):
    shell.stub("gcloud", "exit 1\n")

    result, deleted = revoke()

    assert result.returncode != 0
    assert deleted == []
