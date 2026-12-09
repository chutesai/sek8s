"""CosignClient: single source of truth for cosign verification.

Used by CosignValidator (admission control) and ImageManager (pull-time verify).
Keeps verification logic consistent across cosign version changes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from pathlib import Path
from typing import Optional

from sek8s_common.constants import CHUTES_TLS_ROOTS, MTLS_CLIENT_CERT, MTLS_CLIENT_KEY

from sek8s.config import CosignVerificationConfig
from sek8s.image_utils import extract_registry

logger = logging.getLogger(__name__)

# Avoid cosign writing to $HOME/.sigstore (rekor/TUF cache); system-manager runs
# as unprivileged user with no writable home. In-memory cache works for both
# admission controller and image pull verification.
# DOCKER_CONFIG is set by systemd (shared drop-in); inherit from os.environ — do not override here.
_COSIGN_ENV = {**os.environ, "SIGSTORE_NO_CACHE": "1"}

# The VM's mTLS client identity (shared across all CVM->Chutes mTLS), minted at boot.
# cosign/go-containerregistry ignores /etc/docker/certs.d, so the cert must be passed
# explicitly; it is presented only when registry.chutes.ai requests it, inert otherwise.
# Absent on build/test hosts, where the flags are omitted.
_MTLS_CLIENT_CERT = Path(os.environ.get("SEK8S_MTLS_CLIENT_CERT", MTLS_CLIENT_CERT))
_MTLS_CLIENT_KEY = Path(os.environ.get("SEK8S_MTLS_CLIENT_KEY", MTLS_CLIENT_KEY))


# The Chutes root certificates.
_CHUTES_TLS_ROOTS = Path(os.environ.get("CHUTES_TLS_ROOTS", CHUTES_TLS_ROOTS))
# The registry Chutes serves chute images and signatures from.
_CHUTES_REGISTRY = "registry.chutes.ai"


def _registry_host(reference: str) -> str:
    """The registry host of a reference, compared case-insensitively and without :443."""
    host = extract_registry(reference).lower()
    return host[: -len(":443")] if host.endswith(":443") else host


def _chutes_only(image: str, config: CosignVerificationConfig) -> bool:
    """Whether a cosign run for this image talks to the Chutes registry and nothing else."""
    registries = {_registry_host(image)}
    if config.signature_repository:
        registries.add(_registry_host(config.signature_repository))
    return registries == {_CHUTES_REGISTRY}


def _cosign_env(image: str, config: CosignVerificationConfig) -> dict[str, str]:
    """Environment for one cosign run.

    Names the signature repository when configured. A run that only talks to the Chutes
    registry gets the Chutes root certificates as its trust store: Go reads both a file and a
    directory, so both are set, to the roots file and the directory that holds only it. They are
    set even when the file is missing, so such a run then trusts nothing rather than the system
    store.
    """
    env = _COSIGN_ENV
    if config.signature_repository:
        env = {**env, "COSIGN_REPOSITORY": config.signature_repository}
    if _chutes_only(image, config):
        env = {
            **env,
            "SSL_CERT_FILE": str(_CHUTES_TLS_ROOTS),
            "SSL_CERT_DIR": str(_CHUTES_TLS_ROOTS.parent),
        }
    return env


def _registry_mtls_args() -> list[str]:
    """`--registry-client-cert/key` flags for registry.chutes.ai mTLS, when the leaf exists."""
    if _MTLS_CLIENT_CERT.exists() and _MTLS_CLIENT_KEY.exists():
        return [
            "--registry-client-cert",
            str(_MTLS_CLIENT_CERT),
            "--registry-client-key",
            str(_MTLS_CLIENT_KEY),
        ]
    return []


class CosignRateLimitError(Exception):
    """Raised when upstream registry signals rate limiting."""


class CosignVerificationUnavailableError(Exception):
    """Raised when cosign cannot verify due to network/infra failure."""


def _extract_verified_digest(stdout: str) -> Optional[str]:
    """Extract the image digest from cosign's JSON verification output.

    Cosign outputs a JSON array on success. Each entry contains
    ``critical.image.docker-manifest-digest`` with the verified digest.
    """
    try:
        result = json.loads(stdout)
        if not isinstance(result, list) or not result:
            return None
        critical = result[0].get("critical", {})
        digest = critical.get("image", {}).get("docker-manifest-digest")
        if digest and isinstance(digest, str):
            return digest
    except (json.JSONDecodeError, AttributeError, IndexError, TypeError):
        pass
    return None


class CosignClient:
    """Client for verifying container image signatures via cosign subprocess."""

    # Bound on remembered failure details.
    _MAX_FAILURE_DETAILS = 512

    def __init__(self) -> None:
        self._failure_details: dict[str, str] = {}

    def failure_detail(self, image: str) -> Optional[str]:
        """Return why the last verify of *image* failed, if it did."""
        return self._failure_details.get(image)

    def _record(self, image: str, detail: Optional[str]) -> None:
        if detail is None:
            self._failure_details.pop(image, None)
            return
        if len(self._failure_details) >= self._MAX_FAILURE_DETAILS:
            self._failure_details.clear()
        # Last line of cosign's stderr carries the cause.
        lines = [line for line in detail.strip().splitlines() if line.strip()]
        self._failure_details[image] = (lines[-1] if lines else "cosign failed")[:300]

    async def verify(
        self,
        image: str,
        config: CosignVerificationConfig,
        *,
        timeout: float = 60.0,
    ) -> tuple[bool, Optional[str]]:
        """Verify image signature.

        Returns ``(valid, verified_digest)`` where *verified_digest* is the
        ``sha256:…`` digest extracted from cosign's output on success, or
        ``None`` when verification fails or the digest cannot be parsed.
        """
        if config.verification_method == "key":
            return await self._verify_with_key(image, config, timeout=timeout)
        if config.verification_method == "keyless":
            return await self._verify_keyless(image, config, timeout=timeout)
        logger.error("Unknown verification method: %s", config.verification_method)
        return (False, None)

    async def _verify_with_key(
        self,
        image: str,
        config: CosignVerificationConfig,
        *,
        timeout: float = 60.0,
    ) -> tuple[bool, Optional[str]]:
        """Verify using public key."""
        if not config.public_key or not config.public_key.exists():
            logger.error("Cosign public key not found: %s", config.public_key)
            self._record(image, f"cosign public key not found: {config.public_key}")
            return (False, None)

        cmd = [
            "cosign",
            "verify",
            "--key",
            str(config.public_key),
        ]
        if config.allow_http:
            cmd.append("--allow-http-registry")
        if config.allow_insecure:
            cmd.append("--allow-insecure-registry")
        if config.rekor_url:
            cmd.extend(["--rekor-url", config.rekor_url])
        cmd.extend(_registry_mtls_args())
        cmd.append(image)

        success, stdout, stderr = await self._run_cosign(
            cmd, timeout=timeout, env=_cosign_env(image, config)
        )
        if not success:
            logger.warning("Cosign verify failed for %s: %s", image, stderr)
            self._record(image, stderr)
            return (False, None)
        self._record(image, None)
        return (True, _extract_verified_digest(stdout))

    async def _verify_keyless(
        self,
        image: str,
        config: CosignVerificationConfig,
        *,
        timeout: float = 60.0,
    ) -> tuple[bool, Optional[str]]:
        """Verify using keyless (OIDC)."""
        if not config.keyless_identity_regex or not config.keyless_issuer:
            logger.error("Keyless verification requires identity regex and issuer")
            return (False, None)

        cmd = [
            "cosign",
            "verify",
            "--certificate-identity-regexp",
            config.keyless_identity_regex,
            "--certificate-oidc-issuer",
            config.keyless_issuer,
            image,
        ]
        if config.rekor_url:
            cmd.extend(["--rekor-url", config.rekor_url])
        if config.fulcio_url:
            cmd.extend(["--fulcio-url", config.fulcio_url])
        cmd.extend(_registry_mtls_args())

        success, stdout, stderr = await self._run_cosign(
            cmd, timeout=timeout, env=_cosign_env(image, config)
        )
        self._record(image, None if success else stderr)
        if success:
            try:
                result = json.loads(stdout)
                if isinstance(result, list) and len(result) > 0:
                    return (True, _extract_verified_digest(stdout))
            except json.JSONDecodeError:
                logger.error("Invalid JSON from cosign: %s", stdout)
                return (False, None)
        return (False, None)

    # Every phrase holds a space, which an image reference cannot: a run's output names the
    # image, and the name is the tenant's.
    _RATE_LIMIT_PATTERNS = [
        re.compile(r"\brate limit", re.IGNORECASE),
        re.compile(r"too many requests", re.IGNORECASE),
    ]
    _CONNECTION_FAILURE_INDICATORS = [
        "connection refused",
        "connection reset",
        "dial tcp",
        "i/o timeout",
        "temporary failure",
        "no such host",
        "connection timed out",
    ]

    async def _run_cosign(
        self,
        cmd: list[str],
        timeout: float = 60.0,
        env: Optional[dict[str, str]] = None,
    ) -> tuple[bool, str, str]:
        """Run cosign command. Returns (success, stdout, stderr).
        Raises CosignRateLimitError or CosignVerificationUnavailableError when a failed run's
        errors show one.
        """
        try:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env or _COSIGN_ENV,
            )
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                process.communicate(), timeout=timeout
            )
            stdout = stdout_bytes.decode("utf-8", errors="replace")
            stderr = stderr_bytes.decode("utf-8", errors="replace")

            errors = stderr if process.returncode != 0 else ""
            matched_pattern = next(
                (p.pattern for p in self._RATE_LIMIT_PATTERNS if p.search(errors)),
                None,
            )
            if matched_pattern:
                logger.error(
                    "Cosign rate limit detected for cmd=%s rc=%d pattern=%r\n"
                    "--- stdout ---\n%s\n--- stderr ---\n%s",
                    " ".join(cmd),
                    process.returncode,
                    matched_pattern,
                    stdout.strip() or "(empty)",
                    stderr.strip() or "(empty)",
                )
                raise CosignRateLimitError(
                    "Cosign verification rate limited by upstream registry"
                )
            if process.returncode != 0:
                errors_lower = errors.lower()
                if any(
                    ind in errors_lower for ind in self._CONNECTION_FAILURE_INDICATORS
                ):
                    raise CosignVerificationUnavailableError(
                        stderr or stdout or "Registry/network unavailable"
                    )
            return (process.returncode == 0, stdout, stderr)
        except (CosignRateLimitError, CosignVerificationUnavailableError):
            raise
        except asyncio.TimeoutError:
            logger.error("Cosign timeout after %.0fs", timeout)
            process.kill()
            await process.wait()
            return (False, "", f"cosign timed out after {timeout:.0f}s")
        except FileNotFoundError:
            logger.error("Cosign binary not found")
            return (False, "", "cosign not found")
        except Exception as e:
            logger.exception("Cosign error: %s", e)
            return (False, "", str(e))
