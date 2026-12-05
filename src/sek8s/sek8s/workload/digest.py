"""The image digest a chute pod ran, and how a runtime quote binds it.

The digest is the registry digest of the pod's chute container, and it is the only thing
reported about the pod. What a pod may otherwise contain is decided by the admission policy,
which is part of the measured image; the image that ran is the part only the runtime can
report.

The runtime names a running container's image by its image ID. The registry digest is the
one the pod's image reference was pinned to, and it is used only when the runtime's image
list has that digest for the same image ID.

Inputs are the pod's entries from `crictl ps -o json` and the entries of
`crictl images -o json`. The runtime report data binds the digest as

    sha256(nonce ‖ digest)

over raw bytes, where nonce is the caller's 32-byte value and digest is the 32 bytes of the
sha256 registry digest returned next to the quote.
"""

import hashlib
import re
from typing import Any, Iterable

from sek8s.exceptions import WorkloadDigestError
from sek8s.nonce import validate_quote_nonce

# The admission policy requires a chute pod's workload container to carry this name.
CHUTE_CONTAINER = "chute"

_DIGEST = re.compile(r"sha256:([0-9a-f]{64})")


def _reference_digest(reference: Any) -> str:
    """The digest of an image reference pinned by digest (`name@sha256:...`)."""
    _, at, digest = (
        reference.rpartition("@") if isinstance(reference, str) else ("",) * 3
    )
    if not at or not _DIGEST.fullmatch(digest):
        raise WorkloadDigestError(
            f"Container image is not referenced by digest: {reference!r}"
        )
    return digest


def _chute_container(containers: Iterable[dict]) -> dict:
    """The most recent attempt of the pod's chute container, the only container it runs."""
    containers = list(containers)
    others = sorted({c["metadata"]["name"] for c in containers} - {CHUTE_CONTAINER})
    if others:
        raise WorkloadDigestError(
            f"Pod runs containers other than {CHUTE_CONTAINER!r}: {', '.join(others)}"
        )
    attempts = [c for c in containers if c["metadata"]["name"] == CHUTE_CONTAINER]
    if not attempts:
        raise WorkloadDigestError(f"Pod has no {CHUTE_CONTAINER!r} container")
    return max(attempts, key=lambda c: c["metadata"].get("attempt", 0))


def _registry_digests(images: Iterable[dict], image_id: str) -> set[str]:
    """The registry digests the runtime holds for one image ID."""
    return {
        repo_digest.rpartition("@")[2]
        for image in images
        if image["id"] == image_id
        for repo_digest in image.get("repoDigests") or []
    }


def chute_image_digest(containers: Iterable[dict], images: Iterable[dict]) -> str:
    """The `sha256:...` registry digest one pod ran for its chute container."""
    try:
        chute = _chute_container(list(containers))
        image_id = chute["imageRef"]
        requested = chute["image"]["userSpecifiedImage"]
        known = _registry_digests(images, image_id)
    except (KeyError, TypeError, AttributeError) as e:
        raise WorkloadDigestError(f"Unexpected runtime data for pod: {e!r}") from e

    digest = _reference_digest(requested)
    if digest not in known:
        raise WorkloadDigestError(
            f"Image {image_id!r} is not held under the pod's digest {digest}"
        )
    return digest


def bind_nonce(nonce: str, image_digest: str) -> str:
    """The quote nonce for a pod caller: sha256(nonce ‖ digest), as hex."""
    match = _DIGEST.fullmatch(image_digest)
    if not match:
        raise WorkloadDigestError(f"Not a sha256 image digest: {image_digest!r}")
    return hashlib.sha256(
        bytes.fromhex(validate_quote_nonce(nonce)) + bytes.fromhex(match.group(1))
    ).hexdigest()
