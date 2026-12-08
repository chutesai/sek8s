"""The cosign registry config either loads completely or the admission controller does not start.

A config that cannot be read, or that has no rule for registries it does not list, would otherwise
leave images with no rule. A missing file keeps the require-signature default.
"""

import json
from pathlib import Path

import pytest

from sek8s.config import CosignConfig


def _write(tmp_path, content):
    path = tmp_path / "cosign-registries.json"
    path.write_text(content)
    return path


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        json.dumps({"something": []}),
        json.dumps("registries"),
        json.dumps(
            {"registries": [{"registry": "docker.io", "verification_method": "magic"}]}
        ),
        json.dumps([]),
        json.dumps({"registries": []}),
        json.dumps(
            {"registries": [{"registry": "docker.io", "require_signature": True}]}
        ),
    ],
    ids=[
        "not-json",
        "no-registries-key",
        "string",
        "invalid-entry",
        "empty-list",
        "empty-registries",
        "no-rule-for-unlisted-registries",
    ],
)
def test_unreadable_config_stops_the_service(tmp_path, content):
    with pytest.raises(ValueError, match="Failed to load cosign config"):
        CosignConfig(cosign_registries_file=_write(tmp_path, content))


def test_valid_config_loads(tmp_path):
    content = json.dumps(
        {
            "registries": [
                {
                    "registry": "docker.io",
                    "require_signature": True,
                    "verification_method": "key",
                },
                {
                    "registry": "*",
                    "require_signature": True,
                    "verification_method": "key",
                },
            ]
        }
    )

    config = CosignConfig(cosign_registries_file=_write(tmp_path, content))

    assert [c.registry for c in config.registry_configs] == ["docker.io", "*"]


def test_missing_file_keeps_the_require_signature_default(tmp_path):
    config = CosignConfig(cosign_registries_file=tmp_path / "absent.json")

    assert [(c.registry, c.require_signature) for c in config.registry_configs] == [
        ("*", True)
    ]


def test_the_image_rule_set_loads(tmp_path):
    template = (
        Path(__file__).resolve().parents[2]
        / "ansible/guest/roles/admission-controller/templates/cosign-registries.json.j2"
    )
    rendered = template.read_text().replace(
        "{{ cosign_signature_repository }}", "registry.example/signatures"
    )

    config = CosignConfig(cosign_registries_file=_write(tmp_path, rendered))

    assert "*" in [c.registry for c in config.registry_configs]


CHUTES_KEY = Path("/run/chutes/signing-keys/cosign/chutes.pub")
SYSTEM_KEY = Path("/run/chutes/signing-keys/cosign/system.pub")


def test_system_images_and_chute_images_trust_separate_keys(tmp_path):
    """System images (Docker Hub parachutes, and the reviewed upstream images looked up in the
    signature repository) verify only under system.pub; chute images (registry.chutes.ai and
    every other registry) only under chutes.pub, the key forge signs user images with.
    """
    template = (
        Path(__file__).resolve().parents[2]
        / "ansible/guest/roles/admission-controller/templates/cosign-registries.json.j2"
    )
    rendered = template.read_text().replace(
        "{{ cosign_signature_repository }}", "registry.example/signatures"
    )
    config = CosignConfig(cosign_registries_file=_write(tmp_path, rendered))

    for registry in ("docker.io", "gcr.io", "registry.k8s.io", "nvcr.io", "quay.io"):
        assert (
            config.get_verification_config(registry).public_key == SYSTEM_KEY
        ), registry
    assert (
        config.get_verification_config("docker.io", "parachutes").public_key
        == SYSTEM_KEY
    )
    for registry in ("registry.chutes.ai", "localhost:30500"):
        assert (
            config.get_verification_config(registry).public_key == CHUTES_KEY
        ), registry
