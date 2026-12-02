"""Unit tests for the mutating webhook digest-pinning feature.

Tests cover:
- _extract_verified_digest from cosign JSON output
- DigestPinEntry / CosignConfig.get_pin_ttl whitelist lookup
- _TagVerification cache + CosignValidator.get_pinned_digest
- CosignValidator populates the tag cache with the per-image or default TTL
- strip_tag helper

Pod-level pinning itself is covered in test_pod_digest_pinning.py.
"""

import json
import time
from unittest.mock import patch

import pytest

from sek8s.clients.cosign import _extract_verified_digest
from sek8s.config import (
    AdmissionConfig,
    CosignConfig,
    CosignVerificationConfig,
    DigestPinEntry,
)
from sek8s.image_utils import strip_tag
from sek8s.validators.cosign import CosignValidator, _TagVerification

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def config():
    # Aliased pydantic-settings fields must be constructed via their env alias;
    # field-name kwargs are silently ignored (see no-populate-by-name rationale).
    return AdmissionConfig(
        OPA_URL="http://localhost:8181",
        OPA_TIMEOUT=5.0,
        ALLOWED_REGISTRIES=["docker.io", "gcr.io", "quay.io", "registry.chutes.ai"],
        ENFORCEMENT_MODE="enforce",
    )


# ---------------------------------------------------------------------------
# _extract_verified_digest
# ---------------------------------------------------------------------------


class TestExtractVerifiedDigest:
    def test_valid_cosign_output(self):
        stdout = json.dumps(
            [
                {
                    "critical": {
                        "identity": {"docker-reference": "docker.io/parachutes/foo"},
                        "image": {"docker-manifest-digest": "sha256:abcdef1234567890"},
                        "type": "cosign container image signature",
                    },
                    "optional": {},
                }
            ]
        )
        assert _extract_verified_digest(stdout) == "sha256:abcdef1234567890"

    def test_empty_array(self):
        assert _extract_verified_digest("[]") is None

    def test_invalid_json(self):
        assert _extract_verified_digest("not json") is None

    def test_missing_critical(self):
        assert _extract_verified_digest(json.dumps([{"optional": {}}])) is None

    def test_missing_image_key(self):
        stdout = json.dumps([{"critical": {"identity": {}}}])
        assert _extract_verified_digest(stdout) is None

    def test_empty_string(self):
        assert _extract_verified_digest("") is None

    def test_multiple_signatures_uses_first(self):
        stdout = json.dumps(
            [
                {"critical": {"image": {"docker-manifest-digest": "sha256:first"}}},
                {"critical": {"image": {"docker-manifest-digest": "sha256:second"}}},
            ]
        )
        assert _extract_verified_digest(stdout) == "sha256:first"


# ---------------------------------------------------------------------------
# strip_tag
# ---------------------------------------------------------------------------


class TestStripTag:
    def test_with_tag(self):
        assert (
            strip_tag("docker.io/parachutes/foo:latest") == "docker.io/parachutes/foo"
        )

    def test_with_digest(self):
        assert (
            strip_tag("docker.io/parachutes/foo@sha256:abc123")
            == "docker.io/parachutes/foo"
        )

    def test_short_form(self):
        assert strip_tag("parachutes/foo:v1.2") == "docker.io/parachutes/foo"

    def test_bare_image(self):
        assert strip_tag("nginx:latest") == "docker.io/library/nginx"

    def test_no_tag(self):
        assert strip_tag("nginx") == "docker.io/library/nginx"


# ---------------------------------------------------------------------------
# DigestPinEntry / CosignConfig.get_pin_ttl
# ---------------------------------------------------------------------------


class TestDigestPinWhitelist:
    def test_get_pin_ttl_match(self):
        cfg = CosignConfig(
            digest_pin_whitelist=[
                DigestPinEntry(
                    image="docker.io/parachutes/failed-chute-cleanup", ttl=1800
                ),
            ]
        )
        assert cfg.get_pin_ttl("docker.io/parachutes/failed-chute-cleanup") == 1800

    def test_get_pin_ttl_no_match(self):
        cfg = CosignConfig(
            digest_pin_whitelist=[
                DigestPinEntry(
                    image="docker.io/parachutes/failed-chute-cleanup", ttl=1800
                ),
            ]
        )
        assert cfg.get_pin_ttl("docker.io/parachutes/other-image") == 60

    def test_get_pin_ttl_empty_whitelist(self):
        cfg = CosignConfig(pod_pin_ttl_seconds=15)
        assert cfg.get_pin_ttl("docker.io/parachutes/anything") == 15

    def test_default_ttl(self):
        entry = DigestPinEntry(image="docker.io/parachutes/foo")
        assert entry.ttl == 3600


# ---------------------------------------------------------------------------
# _TagVerification
# ---------------------------------------------------------------------------


class TestTagVerification:
    def test_not_expired(self):
        tv = _TagVerification(
            digest="sha256:abc",
            verified_at=time.monotonic(),
            ttl=3600.0,
        )
        assert not tv.expired

    def test_expired(self):
        tv = _TagVerification(
            digest="sha256:abc",
            verified_at=time.monotonic() - 7200,
            ttl=3600.0,
        )
        assert tv.expired


# ---------------------------------------------------------------------------
# CosignValidator.get_pinned_digest
# ---------------------------------------------------------------------------


class TestGetPinnedDigest:
    def test_returns_digest_when_cached(self, config):
        validator = CosignValidator(config)
        validator._tag_cache["docker.io/parachutes/foo:latest"] = _TagVerification(
            digest="sha256:aaa",
            verified_at=time.monotonic(),
            ttl=3600.0,
        )
        assert (
            validator.get_pinned_digest("docker.io/parachutes/foo:latest")
            == "sha256:aaa"
        )

    def test_returns_none_when_expired(self, config):
        validator = CosignValidator(config)
        validator._tag_cache["docker.io/parachutes/foo:latest"] = _TagVerification(
            digest="sha256:aaa",
            verified_at=time.monotonic() - 7200,
            ttl=3600.0,
        )
        assert validator.get_pinned_digest("docker.io/parachutes/foo:latest") is None

    def test_returns_none_when_not_cached(self, config):
        validator = CosignValidator(config)
        assert validator.get_pinned_digest("docker.io/parachutes/foo:latest") is None


# ---------------------------------------------------------------------------
# CosignValidator._verify_image_signature populates tag cache for whitelisted
# ---------------------------------------------------------------------------


class TestVerifyPopulatesTagCache:
    @pytest.mark.asyncio
    async def test_whitelisted_tag_populates_cache(self, config, tmp_path):
        key_file = tmp_path / "cosign.pub"
        key_file.write_text("test")
        vc = CosignVerificationConfig(
            verification_method="key",
            public_key=key_file,
            rekor_url="https://rekor.sigstore.dev",
        )
        validator = CosignValidator(config)
        validator.cosign_config = CosignConfig(
            digest_pin_whitelist=[
                DigestPinEntry(image="docker.io/parachutes/foo", ttl=1800),
            ]
        )

        async def mock_verify(*args, **kwargs):
            return (True, "sha256:deadbeef")

        image = "docker.io/parachutes/foo:latest"
        with patch.object(validator._cosign_client, "verify", side_effect=mock_verify):
            result = await validator._verify_image_signature(image, vc)

        assert result is True
        assert validator.get_pinned_digest(image) == "sha256:deadbeef"
        assert "docker.io/parachutes/foo@sha256:deadbeef" in validator._cache

    @pytest.mark.asyncio
    async def test_unlisted_tag_uses_default_ttl(self, config, tmp_path):
        key_file = tmp_path / "cosign.pub"
        key_file.write_text("test")
        vc = CosignVerificationConfig(
            verification_method="key",
            public_key=key_file,
            rekor_url="https://rekor.sigstore.dev",
        )
        validator = CosignValidator(config)
        validator.cosign_config = CosignConfig(digest_pin_whitelist=[])

        async def mock_verify(*args, **kwargs):
            return (True, "sha256:deadbeef")

        image = "docker.io/parachutes/foo:latest"
        with patch.object(validator._cosign_client, "verify", side_effect=mock_verify):
            result = await validator._verify_image_signature(image, vc)

        assert result is True
        assert validator.get_pinned_digest(image) == "sha256:deadbeef"
        assert validator._tag_cache[image].ttl == 60.0

    @pytest.mark.asyncio
    async def test_failed_verify_does_not_populate_tag_cache(self, config, tmp_path):
        key_file = tmp_path / "cosign.pub"
        key_file.write_text("test")
        vc = CosignVerificationConfig(
            verification_method="key",
            public_key=key_file,
            rekor_url="https://rekor.sigstore.dev",
        )
        validator = CosignValidator(config)
        validator.cosign_config = CosignConfig(
            digest_pin_whitelist=[
                DigestPinEntry(image="docker.io/parachutes/foo", ttl=1800),
            ]
        )

        async def mock_verify(*args, **kwargs):
            return (False, None)

        image = "docker.io/parachutes/foo:latest"
        with patch.object(validator._cosign_client, "verify", side_effect=mock_verify):
            result = await validator._verify_image_signature(image, vc)

        assert result is False
        assert validator.get_pinned_digest(image) is None
