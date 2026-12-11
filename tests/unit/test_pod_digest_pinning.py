"""Pod images are pinned to their cosign-verified digest at pod creation.

The mutating webhook rewrites each tag-only image of a new Pod to the digest cosign
verified, and the validating webhook requires a digest reference in a Pod for every
registry that requires a signature. Controller templates keep their tags.
"""

import asyncio
import base64
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from sek8s.clients.cosign import CosignClient, CosignVerificationUnavailableError
from sek8s.config import (
    AdmissionConfig,
    CosignConfig,
    CosignRegistryConfig,
    DigestPinEntry,
)
from sek8s.image_utils import pin_to_digest
from sek8s.services.admission_controller import (
    AdmissionController,
    AdmissionWebhookServer,
)

DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64

SIGNED = "parachutes/foo:latest"
SIGNED_INIT = "registry.chutes.ai/chutes/init:v1"
UNSIGNED = "quay.io/other/bar:latest"


class FakeCosign:
    """Stands in for CosignClient.verify: maps image -> digest, counts calls."""

    def __init__(self, digests):
        self.digests = dict(digests)
        self.calls = []
        self.error = None
        self.gate = None
        self.detail = None

    def failure_detail(self, image):
        return self.detail

    async def verify(self, image, config, *, timeout=60.0):
        self.calls.append((image, timeout))
        if self.gate is not None:
            await self.gate.wait()
        if self.error is not None:
            raise self.error
        digest = self.digests.get(image)
        return (digest is not None, digest)


def _cosign_config(tmp_path: Path, **kwargs) -> CosignConfig:
    key = tmp_path / "cosign.pub"
    key.write_text("pub")
    return CosignConfig(
        registry_configs=[
            CosignRegistryConfig(
                registry="quay.io",
                require_signature=False,
                verification_method="disabled",
            ),
            CosignRegistryConfig(
                registry="*", verification_method="key", public_key=key
            ),
        ],
        **kwargs,
    )


@pytest.fixture
def controller(tmp_path):
    # The test key stands in for the system key: these requests are outside `chutes`.
    controller = AdmissionController(
        AdmissionConfig(
            OPA_URL="http://localhost:8181",
            ENFORCEMENT_MODE="enforce",
            SYSTEM_PUBLIC_KEY_PATH=str(tmp_path / "cosign.pub"),
        )
    )
    validator = controller._cosign_validator
    validator.cosign_config = _cosign_config(tmp_path)
    validator._cosign_client = FakeCosign({SIGNED: DIGEST_A, SIGNED_INIT: DIGEST_B})
    return controller


@pytest.fixture
def validator(controller):
    return controller._cosign_validator


def _pod_request(operation="CREATE", containers=(SIGNED,), init=(), old=None):
    def spec(images, init_images=()):
        out = {
            "containers": [
                {"name": f"c{i}", "image": img} for i, img in enumerate(images)
            ]
        }
        if init_images:
            out["initContainers"] = [
                {"name": f"i{i}", "image": img} for i, img in enumerate(init_images)
            ]
        return out

    request = {
        "uid": "u1",
        "operation": operation,
        "namespace": "default",
        "kind": {"kind": "Pod"},
        "object": {"metadata": {"name": "p"}, "spec": spec(containers, init)},
    }
    if old is not None:
        request["oldObject"] = {"metadata": {"name": "p"}, "spec": spec(old)}
    return request


def _template_request(kind):
    pod_spec = {"containers": [{"name": "c0", "image": SIGNED}]}
    spec = {"template": {"spec": pod_spec}}
    if kind == "CronJob":
        spec = {"jobTemplate": {"spec": spec}}
    return {
        "uid": "u2",
        "operation": "CREATE",
        "namespace": "default",
        "kind": {"kind": kind},
        "object": {"metadata": {"name": "t"}, "spec": spec},
    }


# --- pin_to_digest -----------------------------------------------------------


@pytest.mark.parametrize(
    "image, expected",
    [
        ("parachutes/foo:latest", f"parachutes/foo@{DIGEST_A}"),
        ("nginx", f"nginx@{DIGEST_A}"),
        ("docker.io/parachutes/foo:v1", f"docker.io/parachutes/foo@{DIGEST_A}"),
        ("localhost:30500/org/image", f"localhost:30500/org/image@{DIGEST_A}"),
        ("localhost:30500/org/image:tag", f"localhost:30500/org/image@{DIGEST_A}"),
        (f"quay.io/a/b:tag@{DIGEST_B}", f"quay.io/a/b@{DIGEST_A}"),
    ],
)
def test_pin_to_digest_keeps_the_name_as_written(image, expected):
    assert pin_to_digest(image, DIGEST_A) == expected


# --- resolve_pinned_digest ---------------------------------------------------


@pytest.mark.asyncio
async def test_resolve_returns_the_verified_digest_and_reuses_it_within_ttl(validator):
    assert await validator.resolve_pinned_digest(SIGNED) == DIGEST_A
    assert await validator.resolve_pinned_digest(SIGNED) == DIGEST_A
    assert len(validator._cosign_client.calls) == 1


@pytest.mark.asyncio
async def test_resolve_passes_the_configured_timeout_to_cosign(validator):
    await validator.resolve_pinned_digest(SIGNED)
    assert validator._cosign_client.calls == [(SIGNED, 25.0)]


@pytest.mark.asyncio
async def test_resolve_picks_up_a_new_digest_once_the_ttl_has_passed(validator):
    await validator.resolve_pinned_digest(SIGNED)
    validator._cosign_client.digests[SIGNED] = DIGEST_B
    validator._tag_cache[SIGNED].verified_at -= 61

    assert await validator.resolve_pinned_digest(SIGNED) == DIGEST_B


@pytest.mark.asyncio
async def test_resolve_uses_the_per_image_ttl_override(validator, tmp_path):
    validator.cosign_config = _cosign_config(
        tmp_path,
        digest_pin_whitelist=[
            DigestPinEntry(image="docker.io/parachutes/foo", ttl=900)
        ],
    )
    await validator.resolve_pinned_digest(SIGNED)
    assert validator._tag_cache[SIGNED].ttl == 900.0


@pytest.mark.asyncio
async def test_resolve_skips_registries_that_do_not_require_a_signature(validator):
    assert await validator.resolve_pinned_digest(UNSIGNED) is None
    assert validator._cosign_client.calls == []


@pytest.mark.asyncio
async def test_resolve_returns_none_when_the_signature_does_not_verify(validator):
    assert await validator.resolve_pinned_digest("parachutes/unsigned:latest") is None


@pytest.mark.asyncio
async def test_resolve_returns_none_when_the_registry_is_unavailable(validator):
    validator._cosign_client.error = CosignVerificationUnavailableError("dial tcp")
    assert await validator.resolve_pinned_digest(SIGNED) is None


@pytest.mark.asyncio
async def test_concurrent_resolves_of_one_image_share_one_cosign_run(validator):
    cosign = validator._cosign_client
    cosign.gate = asyncio.Event()
    tasks = [
        asyncio.ensure_future(validator.resolve_pinned_digest(SIGNED)) for _ in range(5)
    ]
    await asyncio.sleep(0)
    cosign.gate.set()

    assert await asyncio.gather(*tasks) == [DIGEST_A] * 5
    assert len(cosign.calls) == 1
    assert validator._pin_tasks == {}


@pytest.mark.asyncio
async def test_a_cancelled_caller_does_not_cancel_the_shared_run(validator):
    cosign = validator._cosign_client
    cosign.gate = asyncio.Event()
    first = asyncio.ensure_future(validator.resolve_pinned_digest(SIGNED))
    second = asyncio.ensure_future(validator.resolve_pinned_digest(SIGNED))
    await asyncio.sleep(0)
    first.cancel()
    cosign.gate.set()

    assert await second == DIGEST_A


def test_tag_cache_drops_expired_entries_when_full(validator, monkeypatch):
    monkeypatch.setattr("sek8s.validators.cosign._CACHE_MAX_SIZE", 2)
    validator._put_tag("a:1", DIGEST_A, 60.0)
    validator._put_tag("b:1", DIGEST_A, 60.0)
    validator._tag_cache["a:1"].verified_at -= 61
    validator._put_tag("c:1", DIGEST_A, 60.0)

    assert set(validator._tag_cache) == {"b:1", "c:1"}


# --- build_image_pin_patches -------------------------------------------------


@pytest.mark.asyncio
async def test_pod_create_pins_containers_and_init_containers(controller):
    request = _pod_request(containers=(SIGNED, UNSIGNED), init=(SIGNED_INIT,))

    assert await controller.build_image_pin_patches(request) == [
        {
            "op": "replace",
            "path": "/spec/containers/0/image",
            "value": f"parachutes/foo@{DIGEST_A}",
        },
        {
            "op": "replace",
            "path": "/spec/initContainers/0/image",
            "value": f"registry.chutes.ai/chutes/init@{DIGEST_B}",
        },
    ]


@pytest.mark.asyncio
async def test_one_image_used_by_two_containers_is_verified_once(controller):
    patches = await controller.build_image_pin_patches(
        _pod_request(containers=(SIGNED, SIGNED))
    )
    assert [p["path"] for p in patches] == [
        "/spec/containers/0/image",
        "/spec/containers/1/image",
    ]
    assert len(controller._cosign_validator._cosign_client.calls) == 1


@pytest.mark.parametrize("kind", ["Deployment", "StatefulSet", "Job", "CronJob"])
@pytest.mark.asyncio
async def test_controller_templates_keep_their_tags(controller, kind):
    assert await controller.build_image_pin_patches(_template_request(kind)) == []
    assert controller._cosign_validator._cosign_client.calls == []


@pytest.mark.asyncio
async def test_pod_update_is_not_rewritten(controller):
    assert await controller.build_image_pin_patches(_pod_request("UPDATE")) == []


@pytest.mark.asyncio
async def test_digest_references_are_left_alone(controller):
    request = _pod_request(containers=(f"parachutes/foo@{DIGEST_B}",))
    assert await controller.build_image_pin_patches(request) == []
    assert controller._cosign_validator._cosign_client.calls == []


@pytest.mark.asyncio
async def test_an_image_that_does_not_verify_is_left_as_written(controller):
    request = _pod_request(containers=("parachutes/unsigned:latest", SIGNED))
    patches = await controller.build_image_pin_patches(request)
    assert [p["path"] for p in patches] == ["/spec/containers/1/image"]


@pytest.mark.asyncio
async def test_an_unexpected_error_for_one_image_does_not_stop_the_others(controller):
    validator = controller._cosign_validator
    real = validator.resolve_pinned_digest

    async def resolve(image):
        if image == SIGNED:
            raise RuntimeError("boom")
        return await real(image)

    validator.resolve_pinned_digest = resolve
    patches = await controller.build_image_pin_patches(
        _pod_request(containers=(SIGNED,), init=(SIGNED_INIT,))
    )
    assert [p["path"] for p in patches] == ["/spec/initContainers/0/image"]


@pytest.mark.asyncio
async def test_images_from_registries_off_the_allow_list_are_not_looked_up(controller):
    request = _pod_request(containers=("ghcr.io/foo/bar:latest",))

    assert await controller.build_image_pin_patches(request) == []
    assert controller._cosign_validator._cosign_client.calls == []


# --- validating webhook ------------------------------------------------------


@pytest.mark.asyncio
async def test_validate_rejects_a_tag_reference_in_a_new_pod(validator):
    result = await validator.validate({"request": _pod_request()})

    assert not result.allowed
    assert "must be referenced by digest" in result.messages[0]
    assert validator._cosign_client.calls == []


@pytest.mark.asyncio
async def test_validate_accepts_the_pinned_reference_without_a_second_cosign_run(
    controller, validator
):
    request = _pod_request()
    for patch in await controller.build_image_pin_patches(request):
        request["object"]["spec"]["containers"][0]["image"] = patch["value"]

    result = await validator.validate({"request": request})

    assert result.allowed
    assert len(validator._cosign_client.calls) == 1


@pytest.mark.asyncio
async def test_validate_verifies_a_digest_reference_it_has_not_seen(validator):
    ref = f"parachutes/foo@{DIGEST_B}"
    validator._cosign_client.digests[ref] = DIGEST_B

    result = await validator.validate({"request": _pod_request(containers=(ref,))})

    assert result.allowed
    assert [image for image, _ in validator._cosign_client.calls] == [ref]


@pytest.mark.asyncio
async def test_validate_allows_tags_from_registries_without_a_signature_requirement(
    validator,
):
    result = await validator.validate({"request": _pod_request(containers=(UNSIGNED,))})
    assert result.allowed


@pytest.mark.asyncio
async def test_validate_does_not_apply_the_digest_rule_to_unchanged_images_on_update(
    validator,
):
    request = _pod_request("UPDATE", containers=(SIGNED,), old=(SIGNED,))
    assert (await validator.validate({"request": request})).allowed


@pytest.mark.asyncio
async def test_validate_rejects_a_tag_reference_introduced_by_an_update(validator):
    request = _pod_request("UPDATE", containers=(SIGNED_INIT,), old=(SIGNED,))
    result = await validator.validate({"request": request})

    assert not result.allowed
    assert SIGNED_INIT in result.messages[0]


@pytest.mark.parametrize("kind", ["Deployment", "Job", "CronJob"])
@pytest.mark.asyncio
async def test_validate_still_verifies_tags_in_controller_templates(validator, kind):
    result = await validator.validate({"request": _template_request(kind)})

    assert result.allowed
    assert [image for image, _ in validator._cosign_client.calls] == [SIGNED]


@pytest.mark.asyncio
async def test_rejection_names_the_cosign_failure_when_pinning_was_attempted(
    controller, validator
):
    validator._cosign_client.detail = "no matching signatures"
    request = _pod_request(containers=("parachutes/unsigned:latest",))
    await controller.build_image_pin_patches(request)

    result = await validator.validate({"request": request})

    assert "signature did not verify (no matching signatures)" in result.messages[0]


@pytest.mark.asyncio
async def test_rejection_names_an_unreachable_registry(controller, validator):
    validator._cosign_client.error = CosignVerificationUnavailableError(
        "dial tcp 10.0.0.1:443: i/o timeout"
    )
    request = _pod_request()
    await controller.build_image_pin_patches(request)

    result = await validator.validate({"request": request})

    assert "registry unreachable: dial tcp 10.0.0.1:443" in result.messages[0]


@pytest.mark.asyncio
async def test_rejection_says_when_no_pin_attempt_was_recorded(validator):
    result = await validator.validate({"request": _pod_request()})
    assert "the mutating webhook did not pin it" in result.messages[0]


@pytest.mark.asyncio
async def test_rejection_on_update_says_pinning_happens_at_creation(validator):
    request = _pod_request("UPDATE", containers=(SIGNED_INIT,), old=(SIGNED,))
    result = await validator.validate({"request": request})
    assert "images are pinned only at pod creation" in result.messages[0]


@pytest.mark.asyncio
async def test_a_later_successful_pin_clears_the_recorded_failure(validator):
    validator._cosign_client.error = CosignVerificationUnavailableError("dial tcp")
    await validator.resolve_pinned_digest(SIGNED)
    validator._cosign_client.error = None
    validator._cache.clear()

    assert await validator.resolve_pinned_digest(SIGNED) == DIGEST_A
    assert validator._pin_failures == {}


@pytest.mark.asyncio
async def test_cosign_client_remembers_the_last_line_of_a_failed_verify(
    monkeypatch, tmp_path
):
    key = tmp_path / "cosign.pub"
    key.write_text("pub")
    outcome = {"value": (False, "", "Error: x\nmain.go: no matching signatures\n")}

    async def run(self, cmd, timeout=60.0, env=None):
        return outcome["value"]

    monkeypatch.setattr(CosignClient, "_run_cosign", run)
    client = CosignClient()
    config = CosignRegistryConfig(
        registry="*", verification_method="key", public_key=key
    )

    assert await client.verify(SIGNED, config) == (False, None)
    assert client.failure_detail(SIGNED) == "main.go: no matching signatures"

    outcome["value"] = (True, "[]", "")
    await client.verify(SIGNED, config)
    assert client.failure_detail(SIGNED) is None


@pytest.mark.asyncio
async def test_template_validation_reuses_a_digest_verified_within_its_ttl(validator):
    await validator.resolve_pinned_digest(SIGNED)

    result = await validator.validate({"request": _template_request("Job")})

    assert result.allowed
    assert len(validator._cosign_client.calls) == 1


@pytest.mark.asyncio
async def test_rejection_says_when_cosign_is_still_running(validator):
    cosign = validator._cosign_client
    cosign.gate = asyncio.Event()
    pending = asyncio.ensure_future(validator.resolve_pinned_digest(SIGNED))
    await asyncio.sleep(0)

    result = await validator.validate({"request": _pod_request()})
    cosign.gate.set()
    await pending

    assert "cosign is still verifying it" in result.messages[0]


@pytest.mark.asyncio
async def test_rejection_names_a_registry_off_the_allow_list(validator):
    request = _pod_request(containers=("ghcr.io/foo/bar:latest",))
    result = await validator.validate({"request": request})
    assert "its registry is not on the allow list" in result.messages[0]


# --- /mutate -----------------------------------------------------------------


def test_mutate_endpoint_returns_the_pin_patch_for_a_new_pod(tmp_path):
    server = AdmissionWebhookServer(
        AdmissionConfig(BIND_ADDRESS="127.0.0.1", PORT=8443)
    )
    validator = server.controller._cosign_validator
    validator.cosign_config = _cosign_config(tmp_path)
    validator._cosign_client = FakeCosign({SIGNED: DIGEST_A})

    response = TestClient(server.app).post("/mutate", json={"request": _pod_request()})

    body = response.json()["response"]
    assert body["allowed"] is True
    assert json.loads(base64.b64decode(body["patch"])) == [
        {
            "op": "replace",
            "path": "/spec/containers/0/image",
            "value": f"parachutes/foo@{DIGEST_A}",
        }
    ]


# --- timeouts ----------------------------------------------------------------


def test_cosign_timeout_must_stay_below_the_webhook_cap():
    with pytest.raises(ValidationError):
        CosignConfig(COSIGN_VERIFY_TIMEOUT=30)


@pytest.mark.asyncio
async def test_cosign_process_is_stopped_when_it_times_out(monkeypatch):
    class Process:
        returncode = None
        killed = False

        async def communicate(self):
            await asyncio.sleep(60)

        def kill(self):
            self.killed = True

        async def wait(self):
            return -9

    process = Process()

    async def spawn(*args, **kwargs):
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    # Unavailable, not invalid: an invalid verdict is cached for minutes, so one slow
    # registry call would refuse every retry of the image.
    with pytest.raises(CosignVerificationUnavailableError, match="timed out"):
        await CosignClient()._run_cosign(["cosign", "verify", "x"], timeout=0.01)

    assert process.killed
