"""The registry digest a chute pod ran, and the quote nonce that binds it.

Inputs mirror a pod's entries in `crictl ps -o json` and the entries of `crictl images -o
json`. The result is the digest the container named `chute` was pinned to, confirmed against
the image ID the runtime ran, and nothing else from the runtime's data. A pod running any other
container gets no digest.
"""

import hashlib

import pytest

from sek8s.exceptions import NonceError, WorkloadDigestError
from sek8s.responses import Workload
from sek8s.workload.digest import bind_nonce, chute_image_digest

DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
ID_A = "sha256:" + "1" * 64
ID_B = "sha256:" + "2" * 64
NONCE = "11" * 32


def _container(name="chute", digest=DIGEST_A, image_id=ID_A, attempt=0):
    """One runtime container entry, with the fields a real one carries around those used."""
    return {
        "id": "c" * 64,
        "podSandboxId": "p" * 64,
        "metadata": {"name": name, "attempt": attempt},
        "image": {
            "image": image_id,
            "annotations": {},
            "userSpecifiedImage": f"registry.example/owner-name/{name}@{digest}",
            "runtimeHandler": "",
        },
        "imageId": "",
        "imageRef": image_id,
        "state": "CONTAINER_RUNNING",
        "labels": {
            "io.kubernetes.pod.name": "pod-name-1",
            "io.kubernetes.pod.namespace": "chutes",
            "io.kubernetes.pod.uid": "pod-uid-1",
        },
        "annotations": {"io.kubernetes.container.hash": "hash-1"},
    }


def _image(image_id=ID_A, digests=(DIGEST_A,)):
    return {
        "id": image_id,
        "repoTags": ["registry.example/owner-name/chute:tag-1"],
        "repoDigests": [f"registry.example/owner-name/chute@{d}" for d in digests],
        "size": "1",
    }


IMAGES = [_image(ID_A, (DIGEST_A,)), _image(ID_B, (DIGEST_B,))]


def test_digest_is_the_one_the_chute_container_was_pinned_to():
    assert chute_image_digest([_container("chute", DIGEST_A, ID_A)], IMAGES) == DIGEST_A


@pytest.mark.parametrize("other", ["cache-init", "sidecar"])
def test_pod_running_any_other_container_is_refused(other):
    containers = [
        _container(other, DIGEST_B, ID_B),
        _container("chute", DIGEST_A, ID_A),
    ]

    with pytest.raises(WorkloadDigestError, match=f"other than 'chute': {other}"):
        chute_image_digest(containers, IMAGES)


def test_the_latest_attempt_of_the_chute_container_is_the_one_reported():
    containers = [
        _container("chute", DIGEST_B, ID_B, attempt=2),
        _container("chute", DIGEST_A, ID_A, attempt=1),
    ]

    assert chute_image_digest(containers, IMAGES) == DIGEST_B


def test_digest_does_not_depend_on_input_order():
    one, two = _container("chute", attempt=0), _container("chute", attempt=1)

    assert chute_image_digest([one, two], IMAGES) == chute_image_digest(
        [two, one], list(reversed(IMAGES))
    )


def test_image_held_under_several_digests_reports_the_pinned_one():
    images = [_image(ID_A, (DIGEST_B, DIGEST_A))]

    assert chute_image_digest([_container(digest=DIGEST_A)], images) == DIGEST_A
    assert chute_image_digest([_container(digest=DIGEST_B)], images) == DIGEST_B


def test_pinned_digest_the_runtime_holds_for_another_image_is_refused():
    container = _container(digest=DIGEST_B, image_id=ID_A)

    with pytest.raises(WorkloadDigestError, match="not held under"):
        chute_image_digest([container], IMAGES)


@pytest.mark.parametrize(
    "images", [[], [_image(ID_B, (DIGEST_A,))], [{"id": ID_A, "repoDigests": None}]]
)
def test_image_id_without_the_pinned_digest_is_refused(images):
    with pytest.raises(WorkloadDigestError, match="not held under"):
        chute_image_digest([_container()], images)


@pytest.mark.parametrize(
    "reference",
    [
        None,
        "",
        "registry.example/owner/chute:1",
        "name@sha256:abc",
        "name@md5:" + "a" * 64,
        DIGEST_A,
    ],
)
def test_chute_container_not_referenced_by_digest_is_refused(reference):
    container = _container()
    container["image"]["userSpecifiedImage"] = reference

    with pytest.raises(WorkloadDigestError, match="not referenced by digest"):
        chute_image_digest([container], IMAGES)


def test_pod_without_a_chute_container_is_refused():
    with pytest.raises(WorkloadDigestError, match="no 'chute' container"):
        chute_image_digest([], IMAGES)


def _without(key):
    container = _container()
    del container[key]
    return container


@pytest.mark.parametrize(
    "containers, images",
    [
        ([{}], IMAGES),
        ([{"metadata": {}}], IMAGES),
        (["not-an-entry"], IMAGES),
        ([_without("imageRef")], IMAGES),
        ([_without("image")], IMAGES),
        ([_container()], [{}]),
        ([_container()], ["not-an-entry"]),
        ([_container()], None),
    ],
)
def test_unexpected_runtime_data_is_refused(containers, images):
    with pytest.raises(WorkloadDigestError, match="Unexpected runtime data"):
        chute_image_digest(containers, images)


GPU = '[{"evidence": "gpu"}]'
SWITCH = '[{"evidence": "switch"}]'


def _hash(text):
    return hashlib.sha256(text.encode()).digest()


def _workload(digest=DIGEST_A, chute_id="chute-1", config_id="cfg-1"):
    return Workload(image_digest=digest, chute_id=chute_id, config_id=config_id)


def test_bound_nonce_hashes_the_nonce_workload_and_evidence_bytes():
    expected = hashlib.sha256(
        bytes.fromhex(NONCE)
        + bytes.fromhex("a" * 64)
        + _hash("chute-1")
        + _hash("cfg-1")
        + _hash(GPU)
        + _hash(SWITCH)
    ).hexdigest()

    assert bind_nonce(NONCE, _workload(), GPU, SWITCH) == expected


def test_bound_nonce_without_a_workload_hashes_the_nonce_and_evidence_only():
    expected = hashlib.sha256(
        bytes.fromhex(NONCE) + _hash(GPU) + _hash(SWITCH)
    ).hexdigest()

    assert bind_nonce(NONCE, None, GPU, SWITCH) == expected


def test_bound_nonce_changes_with_every_input():
    base = bind_nonce(NONCE, _workload(), GPU, SWITCH)
    assert base != bind_nonce(NONCE, _workload(digest=DIGEST_B), GPU, SWITCH)
    assert base != bind_nonce(NONCE, _workload(chute_id="chute-2"), GPU, SWITCH)
    assert base != bind_nonce(NONCE, _workload(config_id="cfg-2"), GPU, SWITCH)
    assert base != bind_nonce("22" * 32, _workload(), GPU, SWITCH)
    assert base != bind_nonce(NONCE, _workload(), GPU + " ", SWITCH)
    assert base != bind_nonce(NONCE, _workload(), GPU, "[]")
    # Moving the boundary between two hashed strings moves the value.
    assert bind_nonce(NONCE, None, "ab", "c") != bind_nonce(NONCE, None, "a", "bc")
    assert bind_nonce(NONCE, _workload(chute_id="ab", config_id="c"), GPU, SWITCH) != (
        bind_nonce(NONCE, _workload(chute_id="a", config_id="bc"), GPU, SWITCH)
    )
    assert base == bind_nonce(NONCE.upper(), _workload(), GPU, SWITCH)


@pytest.mark.parametrize("nonce", ["", "abc", "zz" * 32, "11" * 33])
def test_bound_nonce_needs_a_valid_quote_nonce(nonce):
    with pytest.raises(NonceError):
        bind_nonce(nonce, _workload(), GPU, SWITCH)


@pytest.mark.parametrize(
    "digest", ["", "a" * 64, "sha256:abc", "md5:" + "a" * 64, "sha256:" + "A" * 64]
)
def test_bound_nonce_needs_a_sha256_image_digest(digest):
    with pytest.raises(WorkloadDigestError, match="Not a sha256 image digest"):
        bind_nonce(NONCE, _workload(digest=digest), GPU, SWITCH)
