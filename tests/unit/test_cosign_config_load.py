"""The cosign registry config either loads completely or the admission controller does not start.

A config that cannot be read would otherwise leave the cosign validator with no rules outside the
chutes namespace. A missing file keeps the require-signature default.
"""

import json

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
    ],
    ids=["not-json", "no-registries-key", "string", "invalid-entry"],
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
                }
            ]
        }
    )

    config = CosignConfig(cosign_registries_file=_write(tmp_path, content))

    assert [c.registry for c in config.registry_configs] == ["docker.io"]


def test_missing_file_keeps_the_require_signature_default(tmp_path):
    config = CosignConfig(cosign_registries_file=tmp_path / "absent.json")

    assert [(c.registry, c.require_signature) for c in config.registry_configs] == [
        ("*", True)
    ]
