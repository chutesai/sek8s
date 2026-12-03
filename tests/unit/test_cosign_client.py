"""Unit tests for CosignClient registry mTLS flag construction."""

import pytest

import sek8s.clients.cosign as cosign_mod
from sek8s.clients.cosign import CosignClient, _registry_mtls_args
from sek8s.config import CosignVerificationConfig


def _point_leaf_at(monkeypatch, cert, key):
    monkeypatch.setattr(cosign_mod, "_MTLS_CLIENT_CERT", cert)
    monkeypatch.setattr(cosign_mod, "_MTLS_CLIENT_KEY", key)


def test_registry_mtls_args_present_when_leaf_exists(monkeypatch, tmp_path):
    cert = tmp_path / "client.crt"
    key = tmp_path / "client.key"
    cert.write_text("cert")
    key.write_text("key")
    _point_leaf_at(monkeypatch, cert, key)

    assert _registry_mtls_args() == [
        "--registry-client-cert",
        str(cert),
        "--registry-client-key",
        str(key),
    ]


def test_registry_mtls_args_absent_when_leaf_missing(monkeypatch, tmp_path):
    # Only the cert exists; both are required, so no flags emitted.
    cert = tmp_path / "client.crt"
    cert.write_text("cert")
    _point_leaf_at(monkeypatch, cert, tmp_path / "missing.key")
    assert _registry_mtls_args() == []


async def _capture_cmd(monkeypatch, tmp_path, leaf_present):
    """Run _verify_with_key with _run_cosign stubbed, returning the built cmd."""
    key_file = tmp_path / "cosign.pub"
    key_file.write_text("pub")
    if leaf_present:
        cert = tmp_path / "client.crt"
        cert.write_text("c")
        key = tmp_path / "client.key"
        key.write_text("k")
        _point_leaf_at(monkeypatch, cert, key)
    else:
        _point_leaf_at(monkeypatch, tmp_path / "no.crt", tmp_path / "no.key")

    captured = {}

    async def fake_run(self, cmd, timeout=60.0, env=None):
        captured["cmd"] = cmd
        return (True, "[]", "")

    monkeypatch.setattr(CosignClient, "_run_cosign", fake_run)
    config = CosignVerificationConfig(verification_method="key", public_key=key_file)
    await CosignClient()._verify_with_key("registry.chutes.ai/chutes/x:1", config)
    return captured["cmd"]


@pytest.mark.asyncio
async def test_verify_with_key_appends_registry_mtls_flags(monkeypatch, tmp_path):
    cmd = await _capture_cmd(monkeypatch, tmp_path, leaf_present=True)
    assert "--registry-client-cert" in cmd
    assert "--registry-client-key" in cmd
    # Flags precede the positional image argument.
    assert cmd.index("--registry-client-cert") < cmd.index(
        "registry.chutes.ai/chutes/x:1"
    )


@pytest.mark.asyncio
async def test_verify_with_key_omits_flags_when_no_leaf(monkeypatch, tmp_path):
    cmd = await _capture_cmd(monkeypatch, tmp_path, leaf_present=False)
    assert "--registry-client-cert" not in cmd


async def _capture_env(monkeypatch, tmp_path, method, **config_kwargs):
    """Run verify with the subprocess stubbed, returning the environment it was given."""
    captured = {}

    async def fake_exec(*cmd, stdout=None, stderr=None, env=None):
        captured["env"] = env
        captured["cmd"] = list(cmd)

        class Process:
            returncode = 0

            async def communicate(self):
                return (b"[]", b"")

        return Process()

    monkeypatch.setattr(cosign_mod.asyncio, "create_subprocess_exec", fake_exec)
    _point_leaf_at(monkeypatch, tmp_path / "no.crt", tmp_path / "no.key")
    key_file = tmp_path / "cosign.pub"
    key_file.write_text("pub")
    if method == "key":
        config = CosignVerificationConfig(
            verification_method="key", public_key=key_file, **config_kwargs
        )
    else:
        config = CosignVerificationConfig(
            verification_method="keyless",
            keyless_identity_regex="^https://example.test/.*",
            keyless_issuer="https://issuer.example.test",
            **config_kwargs,
        )
    await CosignClient().verify("quay.io/org/app:v1", config)
    return captured


@pytest.mark.parametrize("method", ["key", "keyless"])
@pytest.mark.asyncio
async def test_signature_repository_is_passed_to_cosign_for_that_run(
    monkeypatch, tmp_path, method
):
    captured = await _capture_env(
        monkeypatch,
        tmp_path,
        method,
        signature_repository="registry.example.test/signatures",
    )
    assert captured["env"]["COSIGN_REPOSITORY"] == "registry.example.test/signatures"
    assert captured["env"]["SIGSTORE_NO_CACHE"] == "1"
    # The image is still named as written; only the signature lookup moves.
    assert "quay.io/org/app:v1" in captured["cmd"]


@pytest.mark.asyncio
async def test_no_signature_repository_leaves_cosign_looking_beside_the_image(
    monkeypatch, tmp_path
):
    monkeypatch.delenv("COSIGN_REPOSITORY", raising=False)
    monkeypatch.setattr(cosign_mod, "_COSIGN_ENV", {"SIGSTORE_NO_CACHE": "1"})
    captured = await _capture_env(monkeypatch, tmp_path, "key")
    assert "COSIGN_REPOSITORY" not in captured["env"]


@pytest.mark.asyncio
async def test_signature_repository_does_not_leak_into_later_runs(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(cosign_mod, "_COSIGN_ENV", {"SIGSTORE_NO_CACHE": "1"})
    await _capture_env(
        monkeypatch,
        tmp_path,
        "key",
        signature_repository="registry.example.test/signatures",
    )
    captured = await _capture_env(monkeypatch, tmp_path, "key")
    assert "COSIGN_REPOSITORY" not in captured["env"]
    assert cosign_mod._COSIGN_ENV == {"SIGSTORE_NO_CACHE": "1"}
