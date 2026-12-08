"""
Unit tests for CosignValidator dual-key rule logic.

Tests cover _require_ctx_key and _get_rules_for_context without any
network calls or real cosign binary.  CosignConfig.get_verification_config
is mocked to return controlled CosignVerificationConfig objects.
"""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from sek8s.config import AdmissionConfig, CosignConfig, CosignVerificationConfig
from sek8s.validators.cosign import CosignValidator, ValidationContext

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

CHUTES_KEY = Path("/run/chutes/signing-keys/cosign/chutes.pub")
SYSTEM_KEY = Path("/run/chutes/signing-keys/cosign/system.pub")
UNKNOWN_KEY = Path("/run/chutes/signing-keys/cosign/unknown.pub")


@pytest.fixture
def admission_config():
    return AdmissionConfig(
        opa_url="http://localhost:8181",
        allowed_registries=["docker.io", "5abc.localregistry.chutes.ai:30500"],
        enforcement_mode="enforce",
        CHUTES_PUBLIC_KEY_PATH=str(CHUTES_KEY),
        SYSTEM_PUBLIC_KEY_PATH=str(SYSTEM_KEY),
    )


@pytest.fixture
def validator(admission_config):
    return CosignValidator(admission_config)


def _make_vc(key: Path) -> CosignVerificationConfig:
    """Return a key-based CosignVerificationConfig pointing at *key*."""
    return CosignVerificationConfig(
        require_signature=True,
        verification_method="key",
        public_key=key,
    )


CHUTE_IMAGE = "registry.chutes.ai/user/chute@sha256:" + "c" * 64
CLEANER_IMAGE = "docker.io/parachutes/cache-cleaner@sha256:" + "d" * 64
AGENT_IMAGE = "docker.io/parachutes/chutes-agent@sha256:" + "e" * 64


def _pod_spec(containers=(), init=(), ephemeral=()):
    spec = {
        "containers": [
            {"name": f"c{i}", "image": im} for i, im in enumerate(containers)
        ]
    }
    if init:
        spec["initContainers"] = [
            {"name": f"i{i}", "image": im} for i, im in enumerate(init)
        ]
    if ephemeral:
        spec["ephemeralContainers"] = [
            {"name": f"e{i}", "image": im} for i, im in enumerate(ephemeral)
        ]
    return spec


def _ctx(validator, namespace, kind, spec, keys):
    """A context for a request of `kind` whose pod spec is `spec`; `keys` maps image -> the key
    its registry rule names (None for an image no rule covers)."""
    if kind == "Pod":
        obj = {"spec": spec}
    elif kind == "CronJob":
        obj = {"spec": {"jobTemplate": {"spec": {"template": {"spec": spec}}}}}
    else:
        obj = {"spec": {"template": {"spec": spec}}}
    request = {"kind": {"kind": kind}, "namespace": namespace, "object": obj}
    cosign_config = MagicMock(spec=CosignConfig)

    def _vc(registry, org="", repo=""):
        for image, key in keys.items():
            if image.startswith(f"{registry}/{org}/{repo}".replace("//", "/")):
                return _make_vc(key) if key else None
        return None

    cosign_config.get_verification_config.side_effect = _vc
    ctx = ValidationContext(
        config=validator.config,
        request=request,
        namespace=namespace,
        images=validator.extract_images(obj),
        cosign_config=cosign_config,
        validator=validator,
    )
    validator._get_rules_for_context(ctx)
    return ctx


# ---------------------------------------------------------------------------
# _require_ctx_key: which key each image may use
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["Pod", "Job", "CronJob"])
async def test_a_chute_pod_uses_the_chutes_key_and_its_init_containers_the_system_key(
    validator, kind
):
    spec = _pod_spec(containers=[CHUTE_IMAGE], init=[CLEANER_IMAGE])
    ctx = _ctx(
        validator,
        "chutes",
        kind,
        spec,
        {CHUTE_IMAGE: CHUTES_KEY, CLEANER_IMAGE: SYSTEM_KEY},
    )

    assert await validator._require_ctx_key(ctx) == []


@pytest.mark.asyncio
async def test_a_chute_container_under_the_system_key_is_refused(validator):
    ctx = _ctx(
        validator,
        "chutes",
        "Pod",
        _pod_spec(containers=[AGENT_IMAGE]),
        {AGENT_IMAGE: SYSTEM_KEY},
    )

    assert await validator._require_ctx_key(ctx) == [
        f"Image {AGENT_IMAGE} uses a cosign key not accepted for it in chutes"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["init", "ephemeral"])
async def test_a_non_main_container_under_the_chutes_key_is_refused(validator, field):
    spec = _pod_spec(containers=[CHUTE_IMAGE], **{field: [CHUTE_IMAGE + "0"]})
    other = CHUTE_IMAGE + "0"
    ctx = _ctx(
        validator, "chutes", "Pod", spec, {other: CHUTES_KEY, CHUTE_IMAGE: CHUTES_KEY}
    )

    assert await validator._require_ctx_key(ctx) == [
        f"Image {other} uses a cosign key not accepted for it in chutes"
    ]


@pytest.mark.asyncio
async def test_an_image_used_as_main_and_init_container_is_refused(validator):
    spec = _pod_spec(containers=[CHUTE_IMAGE], init=[CHUTE_IMAGE])
    ctx = _ctx(validator, "chutes", "Pod", spec, {CHUTE_IMAGE: CHUTES_KEY})

    assert len(await validator._require_ctx_key(ctx)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "namespace", ["chutes-system", "attestation-system", "kube-system", "default"]
)
async def test_other_namespaces_accept_only_the_system_key(validator, namespace):
    spec = _pod_spec(containers=[AGENT_IMAGE, CHUTE_IMAGE])
    ctx = _ctx(
        validator,
        namespace,
        "Pod",
        spec,
        {AGENT_IMAGE: SYSTEM_KEY, CHUTE_IMAGE: CHUTES_KEY},
    )

    assert await validator._require_ctx_key(ctx) == [
        f"Image {CHUTE_IMAGE} uses a cosign key not accepted for it in {namespace}"
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("namespace", ["chutes", "chutes-system"])
async def test_an_unknown_key_is_refused_everywhere(validator, namespace):
    ctx = _ctx(
        validator,
        namespace,
        "Pod",
        _pod_spec(containers=[CHUTE_IMAGE]),
        {CHUTE_IMAGE: UNKNOWN_KEY},
    )

    assert len(await validator._require_ctx_key(ctx)) == 1


@pytest.mark.asyncio
async def test_an_image_no_rule_covers_is_left_to_signature_verification(validator):
    ctx = _ctx(
        validator,
        "chutes",
        "Pod",
        _pod_spec(containers=[CHUTE_IMAGE]),
        {CHUTE_IMAGE: None},
    )

    assert await validator._require_ctx_key(ctx) == []


@pytest.mark.parametrize("namespace", ["chutes", "chutes-system"])
def test_the_key_rule_runs_in_every_namespace(validator, namespace):
    ctx = _ctx(validator, namespace, "Pod", _pod_spec(containers=[CHUTE_IMAGE]), {})

    assert validator._require_ctx_key in validator._get_rules_for_context(ctx)


# ---------------------------------------------------------------------------
# AdmissionConfig field wiring
# ---------------------------------------------------------------------------


def test_admission_config_default_key_paths():
    """AdmissionConfig defaults point to the dynamic signing-keys tmpfs paths."""
    cfg = AdmissionConfig(opa_url="http://localhost:8181")
    assert cfg.chutes_public_key_path == Path(
        "/run/chutes/signing-keys/cosign/chutes.pub"
    )
    assert cfg.system_public_key_path == Path(
        "/run/chutes/signing-keys/cosign/system.pub"
    )


def test_admission_config_key_paths_override():
    """CHUTES_PUBLIC_KEY_PATH and SYSTEM_PUBLIC_KEY_PATH env aliases are respected."""
    cfg = AdmissionConfig(
        opa_url="http://localhost:8181",
        CHUTES_PUBLIC_KEY_PATH="/tmp/my-chutes.pub",
        SYSTEM_PUBLIC_KEY_PATH="/tmp/my-system.pub",
    )
    assert cfg.chutes_public_key_path == Path("/tmp/my-chutes.pub")
    assert cfg.system_public_key_path == Path("/tmp/my-system.pub")


@pytest.mark.asyncio
@pytest.mark.parametrize("namespace", ["chutes", "default", "kube-system"])
async def test_an_image_no_rule_covers_is_refused(validator, namespace):
    image = "docker.io/someorg/unconfigured@sha256:" + "a" * 64
    mock_cosign = MagicMock(spec=CosignConfig)
    mock_cosign.get_verification_config.return_value = None
    ctx = ValidationContext(
        config=validator.config,
        request={"kind": {"kind": "Pod"}},
        namespace=namespace,
        images=[image],
        cosign_config=mock_cosign,
        validator=validator,
    )

    violations = await validator._verify_cosign_config(ctx)

    assert violations == [
        f"Image {image}: no signature rule covers docker.io/someorg/unconfigured"
    ]
