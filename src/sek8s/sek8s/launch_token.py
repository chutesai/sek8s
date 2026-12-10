"""Launch token exchange at chute Pod CREATE.

The miner writes a chute's launch token into the Job it schedules, so the miner holds it. When the
Job's Pod is created, the mutating webhook trades that token at the validator, over this VM's mTLS
identity, for one the API binds to this server; from then on the API accepts only the exchanged
one. It goes into a Secret in chutes, which miners cannot read, and the pod's env points at it.
The original moves to the Pod's chutes.ai/launch-token annotation, where the policy still checks
it (cache path, pinned image).

Only a token that verifies under the launch-token key, names a config, and is bound to the image
the chute container is pinned to is exchanged, so the exchanged token reaches only a pod running
the chute's own image, and nothing is sent to the validator for any other token.

A chute Pod whose token is refused or whose exchange fails is denied, so no pod runs, or pulls its
image, on a token the miner holds. The validating policy also refuses a chute Pod created with the
token still written in plain, for any path that skips this webhook's patches.
"""

import base64
import json
import logging
import ssl
import uuid
from typing import List, Optional

import aiohttp
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from sek8s.config import AdmissionConfig

logger = logging.getLogger(__name__)

CHUTES_NAMESPACE = "chutes"
CHUTE_CONTAINER = "chute"
LAUNCH_TOKEN_ENV = "CHUTES_LAUNCH_JWT"  # nosec B105
LAUNCH_TOKEN_ANNOTATION = "chutes.ai/launch-token"  # nosec B105
SECRET_KEY = "token"  # nosec B105


class LaunchTokenRefused(Exception):
    """A new chute Pod is denied: its launch token was refused or could not be exchanged."""


def secret_name(config_id: str) -> str:
    return f"chute-launch-{config_id}"


class LaunchTokenExchanger:
    """Builds the patches that move a new chute Pod onto its exchanged launch token."""

    def __init__(self, config: AdmissionConfig):
        self.config = config

    async def build_patches(self, req: dict, image_pins: List[dict]) -> List[dict]:
        """JSON Patch operations for a chute Pod CREATE whose token is still written in plain.

        Raises LaunchTokenRefused, with the reason the miner is told, when the token is refused or
        the exchange fails.

        ``image_pins`` are the patches pinning the Pod's images to their verified digests, made in
        the same webhook call: the chute image is checked as they leave it.
        """
        if (
            req.get("kind", {}).get("kind") != "Pod"
            or req.get("operation") != "CREATE"
            or req.get("namespace") != CHUTES_NAMESPACE
            or req.get("dryRun")
        ):
            return []
        pod = req.get("object") or {}
        found = _plain_launch_token(pod)
        if found is None:
            return []
        env_path, token = found
        claims = _verified_claims(token, self._public_key())
        owner = _controller_owner(pod)
        refusal = _refusal(claims, _chute_image(pod, image_pins), owner)
        if refusal or claims is None or owner is None:
            logger.warning("Launch token not exchanged: %s", refusal)
            raise LaunchTokenRefused(f"Chute launch token refused: {refusal}")
        config_id = claims["sub"]

        try:
            exchanged = await self._exchange(config_id, token)
            await self._store(config_id, exchanged, owner)
        except Exception as exc:
            logger.warning(
                "Launch token exchange failed for config %s: %s", config_id, exc
            )
            raise LaunchTokenRefused(
                f"Chute launch token exchange failed for config {config_id}"
            ) from exc

        logger.info("Launch token exchanged for config %s", config_id)
        return [
            {
                "op": "replace",
                "path": env_path,
                "value": {
                    "name": LAUNCH_TOKEN_ENV,
                    "valueFrom": {
                        "secretKeyRef": {
                            "name": secret_name(config_id),
                            "key": SECRET_KEY,
                        }
                    },
                },
            },
            _annotation_patch(pod, token),
        ]

    async def _exchange(self, config_id: str, token: str) -> str:
        """The token the validator binds to this server, for the original ``token``."""
        context = self.config.ssl_context()
        url = (
            f"{self.config.validator_base_url.rstrip('/')}"
            f"/instances/launch_config/{config_id}/exchange"
        )
        async with aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(ssl=context), timeout=self._timeout()
        ) as session:
            async with session.post(url, json={"token": token}) as resp:
                if resp.status != 200:
                    raise RuntimeError(
                        f"validator answered {resp.status}: {await resp.text()}"
                    )
                return (await resp.json())["token"]

    async def _store(self, config_id: str, exchanged: str, owner: dict) -> None:
        """Create the pod's Secret, owned by its controller so it goes when the Job does.

        It already existing is fine: the exchange is idempotent for this server, so it holds the
        same token.
        """
        creds = self.config.kube_credentials_dir
        context = ssl.create_default_context(cafile=str(creds / "ca.crt"))
        headers = {"Authorization": f"Bearer {(creds / 'token').read_text().strip()}"}
        url = f"{self.config.kube_api_url.rstrip('/')}/api/v1/namespaces/{CHUTES_NAMESPACE}/secrets"
        body = {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {
                "name": secret_name(config_id),
                "namespace": CHUTES_NAMESPACE,
                "ownerReferences": [owner],
            },
            "type": "Opaque",
            "stringData": {SECRET_KEY: exchanged},
        }
        async with aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(ssl=context), timeout=self._timeout()
        ) as session:
            async with session.post(url, json=body, headers=headers) as resp:
                if resp.status not in (201, 409):
                    raise RuntimeError(
                        f"API server answered {resp.status}: {await resp.text()}"
                    )

    def _timeout(self) -> aiohttp.ClientTimeout:
        return aiohttp.ClientTimeout(total=self.config.launch_token_exchange_timeout)

    def _public_key(self) -> str:
        """The launch-token PEM, or "" while it is unreadable (no token then verifies)."""
        try:
            return self.config.launch_token_public_key_path.read_text()
        except (OSError, ValueError) as exc:
            logger.warning("Launch token public key unavailable: %s", exc)
            return ""


def _chute_container(pod: dict) -> Optional[tuple]:
    """(index, container) of the pod's chute container; both the token and the image come from it."""
    for c, container in enumerate((pod.get("spec") or {}).get("containers") or []):
        if container.get("name") == CHUTE_CONTAINER:
            return c, container
    return None


def _plain_launch_token(pod: dict) -> Optional[tuple]:
    """(JSON Patch path of the chute container's token env, its value), if written in plain."""
    found = _chute_container(pod)
    if found is None:
        return None
    c, container = found
    for e, env in enumerate(container.get("env") or []):
        if env.get("name") == LAUNCH_TOKEN_ENV and env.get("value"):
            return f"/spec/containers/{c}/env/{e}", env["value"]
    return None


def _b64(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


def _verified_claims(token: str, public_key_pem: str) -> Optional[dict]:
    """The claims of an ES256 token from the API that verifies under ``public_key_pem``."""
    try:
        header_part, payload_part, signature_part = token.split(".")
        header = json.loads(_b64(header_part))
        claims = json.loads(_b64(payload_part))
        signature = _b64(signature_part)
        key = serialization.load_pem_public_key(public_key_pem.encode())
        if (
            not isinstance(header, dict)
            or header.get("alg") != "ES256"
            or not isinstance(claims, dict)
            or len(signature) != 64
            or not isinstance(key, ec.EllipticCurvePublicKey)
        ):
            return None
        key.verify(
            encode_dss_signature(
                int.from_bytes(signature[:32], "big"),
                int.from_bytes(signature[32:], "big"),
            ),
            f"{header_part}.{payload_part}".encode(),
            ec.ECDSA(hashes.SHA256()),
        )
    # Any failure is a token that does not verify: malformed JSON can raise past ValueError
    # (RecursionError), and a key on an unsupported curve raises UnsupportedAlgorithm.
    except Exception:  # noqa: BLE001
        return None
    return claims if claims.get("iss") == "chutes" else None


def _refusal(claims: Optional[dict], chute_image: str, owner: Optional[dict]) -> str:
    """Why the token is not exchanged for this pod, or "" when it is."""
    if claims is None:
        return "the token does not verify"
    sub = claims.get("sub")
    try:
        if not isinstance(sub, str) or str(uuid.UUID(sub)) != sub:
            return "the token's sub is not a config id"
    except ValueError:
        return "the token's sub is not a config id"
    digest = claims.get("image_oci_digest")
    parts = chute_image.split("@")
    pinned = parts[1] if len(parts) == 2 else ""
    if not isinstance(digest, str) or not digest or digest != pinned:
        return "the chute container is not pinned to the token's image"
    if owner is None:
        return "the pod has no controller"
    return ""


def _chute_image(pod: dict, image_pins: List[dict]) -> str:
    """The chute container's image as the pin patches leave it."""
    found = _chute_container(pod)
    if found is None:
        return ""
    c, container = found
    path = f"/spec/containers/{c}/image"
    pinned = [p.get("value") for p in image_pins if p.get("path") == path]
    return str(pinned[-1] if pinned else container.get("image") or "")


def _controller_owner(pod: dict) -> Optional[dict]:
    """The pod's controller as an owner reference for its Secret.

    Without blockOwnerDeletion, which would need rights on the owner beyond creating Secrets.
    """
    for ref in (pod.get("metadata") or {}).get("ownerReferences") or []:
        if ref.get("controller"):
            return {key: ref[key] for key in ("apiVersion", "kind", "name", "uid")}
    return None


def _annotation_patch(pod: dict, token: str) -> dict:
    """Record the original token in the Pod's annotations, replacing any value already there."""
    if (pod.get("metadata") or {}).get("annotations") is None:
        return {
            "op": "add",
            "path": "/metadata/annotations",
            "value": {LAUNCH_TOKEN_ANNOTATION: token},
        }
    key = LAUNCH_TOKEN_ANNOTATION.replace("~", "~0").replace("/", "~1")
    return {"op": "add", "path": f"/metadata/annotations/{key}", "value": token}
