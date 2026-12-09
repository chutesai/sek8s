"""Launch token exchange at chute Pod CREATE.

The miner writes a chute's launch token into the Job it schedules, so the miner holds it. When the
Job's Pod is created, the mutating webhook trades that token at the validator, over this VM's mTLS
identity, for one the API binds to this server; from then on the API accepts only the exchanged
one. It goes into a Secret in chutes, which miners cannot read, and the pod's env points at it.
The original moves to the Pod's chutes.ai/launch-token annotation, where the policy still checks
it (cache path, pinned image).

Any failure leaves the pod as written. Its claim then carries the original token, which the API
refuses for a 1.6.0 server, so the launch fails rather than running with a token the miner holds.
"""

import base64
import json
import logging
import ssl
from typing import List, Optional

import aiohttp

from sek8s.config import AdmissionConfig

logger = logging.getLogger(__name__)

CHUTES_NAMESPACE = "chutes"
CHUTE_CONTAINER = "chute"
LAUNCH_TOKEN_ENV = "CHUTES_LAUNCH_JWT"  # nosec B105
LAUNCH_TOKEN_ANNOTATION = "chutes.ai/launch-token"  # nosec B105
SECRET_KEY = "token"  # nosec B105


def secret_name(config_id: str) -> str:
    return f"chute-launch-{config_id}"


class LaunchTokenExchanger:
    """Builds the patches that move a new chute Pod onto its exchanged launch token."""

    def __init__(self, config: AdmissionConfig):
        self.config = config

    async def build_patches(self, req: dict) -> List[dict]:
        """JSON Patch operations for a chute Pod CREATE whose token is still written in plain."""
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
        config_id = _config_id(token)
        owner = _controller_owner(pod)
        if not config_id or owner is None:
            logger.warning(
                "Launch token not exchanged: %s",
                (
                    "no config id in the token"
                    if not config_id
                    else "the pod has no controller"
                ),
            )
            return []

        try:
            exchanged = await self._exchange(config_id, token)
            await self._store(config_id, exchanged, owner)
        except Exception as exc:
            logger.warning(
                "Launch token exchange failed for config %s: %s", config_id, exc
            )
            return []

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


def _plain_launch_token(pod: dict) -> Optional[tuple]:
    """(JSON Patch path of the chute container's token env, its value), if written in plain."""
    for c, container in enumerate((pod.get("spec") or {}).get("containers") or []):
        if container.get("name") != CHUTE_CONTAINER:
            continue
        for e, env in enumerate(container.get("env") or []):
            if env.get("name") == LAUNCH_TOKEN_ENV and env.get("value"):
                return f"/spec/containers/{c}/env/{e}", env["value"]
    return None


def _config_id(token: str) -> Optional[str]:
    """The token's ``sub``, read without verifying: the validator verifies it in the exchange."""
    try:
        payload = token.split(".")[1]
        claims = json.loads(
            base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        )
    except (IndexError, ValueError):
        return None
    sub = claims.get("sub") if isinstance(claims, dict) else None
    return sub if isinstance(sub, str) and sub else None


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
