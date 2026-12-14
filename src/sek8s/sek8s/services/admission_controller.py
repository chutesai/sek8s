#!/usr/bin/env python3
"""
TEE K3s Admission Controller with OPA Integration
Phase 4a - Basic Python + OPA
"""

import asyncio
import base64
import json
import logging
import time
from typing import Any, Dict, List, Optional

import orjson
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.responses import Response

from sek8s.config import AdmissionConfig
from sek8s.image_utils import (
    extract_registry,
    is_digest_pinned_reference,
    pin_to_digest,
)
from sek8s.launch_token import LaunchTokenExchanger, LaunchTokenRefused
from sek8s.server import WebServer
from sek8s.services.admission_models import (
    AdmissionResponseBody,
    AdmissionReviewResponse,
    AdmissionStatus,
    SubjectAccessReviewResponse,
)
from sek8s.validators.base import ValidatorBase
from sek8s.validators.cosign import CosignValidator
from sek8s.validators.gpu_exclusivity import GpuExclusivityValidator
from sek8s.validators.opa import OPAValidator
from sek8s.validators.registry import RegistryValidator

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

_ACCESS_LOG_INTERVAL_SECONDS = 60

CHUTES_NAMESPACE = "chutes"

# The seccomp profile every chutes Pod runs under: user-workload.json from the kubelet's seccomp
# directory (the k3s role installs it). The admission policy requires the same value.
CHUTES_SECCOMP_PROFILE = {"type": "Localhost", "localhostProfile": "user-workload.json"}

# Pre-serialized SubjectAccessReview "no opinion" response.  Returned for the
# vast majority of authorize requests; avoids Pydantic validation/serialization
# and JSON encoding on every call (~16 req/s at steady state).
_NO_OPINION_BODY: bytes = orjson.dumps(
    {
        "apiVersion": "authorization.k8s.io/v1",
        "kind": "SubjectAccessReview",
        "status": {"allowed": False, "denied": False},
    }
)


class _BatchAccessLog(logging.Filter):
    """Suppress individual 'POST /validate 200', 'POST /mutate 200', and
    'POST /authorize 200' uvicorn access-log lines and instead emit a single
    count every 60 seconds."""

    def __init__(self) -> None:
        super().__init__()
        self._validate_ok: int = 0
        self._mutate_ok: int = 0
        self._authorize_ok: int = 0
        self._last_flush = time.monotonic()

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        is_ok = "200" in msg
        suppress = False

        if is_ok and "/validate" in msg:
            self._validate_ok += 1
            suppress = True
        elif is_ok and "/mutate" in msg:
            self._mutate_ok += 1
            suppress = True
        elif is_ok and "/authorize" in msg:
            self._authorize_ok += 1
            suppress = True

        self._maybe_flush()
        return not suppress

    def _maybe_flush(self) -> None:
        now = time.monotonic()
        if now - self._last_flush < _ACCESS_LOG_INTERVAL_SECONDS:
            return
        self._last_flush = now
        total = self._validate_ok + self._mutate_ok + self._authorize_ok
        if total > 0:
            logger.info(
                "Webhooks: %d requests in last %ds (validate=%d, mutate=%d, authorize=%d)",
                total,
                _ACCESS_LOG_INTERVAL_SECONDS,
                self._validate_ok,
                self._mutate_ok,
                self._authorize_ok,
            )
        self._validate_ok = 0
        self._mutate_ok = 0
        self._authorize_ok = 0


logging.getLogger("uvicorn.access").addFilter(_BatchAccessLog())


class AdmissionController:
    """Main admission controller that orchestrates validation."""

    def __init__(self, config: AdmissionConfig):
        self.config = config

        self.validators: List[ValidatorBase] = []
        self._init_validators()
        self.launch_tokens = LaunchTokenExchanger(config)

        logger.info(
            "Admission controller initialized with %d validators", len(self.validators)
        )

    def _init_validators(self):
        """Initialize all configured validators."""
        self.validators.append(OPAValidator(self.config))
        registry = RegistryValidator(self.config)
        self.validators.append(registry)
        self._registry_validator = registry

        cosign = CosignValidator(self.config)
        self.validators.append(cosign)
        self._cosign_validator = cosign
        self.validators.append(GpuExclusivityValidator(self.config))

        logger.info(
            "Initialized validators: %s",
            [v.__class__.__name__ for v in self.validators],
        )

    async def validate_admission(
        self, admission_review: Dict
    ) -> AdmissionReviewResponse:
        """
        Main validation entry point.

        Args:
            admission_review: Kubernetes admission review request

        Returns:
            Admission review response
        """
        start_time = time.time()
        request = admission_review.get("request", {})
        uid = request.get("uid", "unknown")
        kind = request.get("kind", {}).get("kind", "unknown")
        operation = request.get("operation", "unknown")
        namespace = request.get("namespace", "default")

        logger.debug(
            "Processing admission request: uid=%s, kind=%s, operation=%s, namespace=%s",
            uid,
            kind,
            operation,
            namespace,
        )

        try:
            validation_tasks = [
                validator.validate(admission_review) for validator in self.validators
            ]

            results = await asyncio.gather(*validation_tasks, return_exceptions=True)

            allowed = True
            messages: list[str] = []
            warnings: list[str] = []

            for i, result in enumerate(results):
                validator_name = self.validators[i].__class__.__name__

                if isinstance(result, BaseException):
                    logger.error("Validator %s failed: %s", validator_name, result)
                    allowed = False
                    messages.append(f"{validator_name}: Internal error")
                    continue

                if not result.allowed:
                    allowed = False
                    messages.extend(result.messages)

                warnings.extend(result.warnings)

                logger.debug(
                    "Validator %s: allowed=%s, messages=%d, warnings=%d",
                    validator_name,
                    result.allowed,
                    len(result.messages),
                    len(result.warnings),
                )

            response = self._build_response(
                uid=uid, allowed=allowed, messages=messages, warnings=warnings
            )

            elapsed = time.time() - start_time

            logger.debug(
                "Admission decision for %s: allowed=%s, duration=%.3fs",
                uid,
                allowed,
                elapsed,
            )

            return response

        except Exception as e:
            logger.exception("Unexpected error processing admission request %s", uid)

            return self._build_response(
                uid=uid,
                allowed=False,
                messages=[f"Internal error: {str(e)}"],
                warnings=[],
            )

    def _build_response(
        self, uid: str, allowed: bool, messages: List[str], warnings: List[str]
    ) -> AdmissionReviewResponse:
        """Build admission review response."""
        body = AdmissionResponseBody(
            uid=uid,
            allowed=allowed,
            status=AdmissionStatus(message="; ".join(messages)) if messages else None,
            warnings=warnings or None,
        )
        return AdmissionReviewResponse(response=body)

    async def health_check(self) -> Dict:
        """Check health of all validators."""
        health_status: Dict[str, Any] = {"healthy": True, "validators": {}}

        for validator in self.validators:
            try:
                is_healthy = await validator.health_check()
                health_status["validators"][validator.__class__.__name__] = {
                    "healthy": is_healthy
                }
                if not is_healthy:
                    health_status["healthy"] = False
            except Exception as e:
                health_status["validators"][validator.__class__.__name__] = {
                    "healthy": False,
                    "error": str(e),
                }
                health_status["healthy"] = False

        return health_status

    def evaluate_authorization_raw(
        self,
        spec: Dict[str, Any],
        resource_attrs: Optional[Dict[str, Any]],
    ) -> SubjectAccessReviewResponse:
        """Core authorization logic operating on plain dicts.

        Denies pods/log in the chutes namespace, which holds only chute workloads, to every
        user outside system:masters. Returns NoOpinion for everything else, leaving the
        decision to RBAC.

        The handler calls this directly with orjson-parsed dicts to avoid
        Pydantic model construction on the hot path.
        """
        if not resource_attrs:
            return SubjectAccessReviewResponse.no_opinion()

        is_chute_log = (
            resource_attrs.get("resource") == "pods"
            and resource_attrs.get("subresource") == "log"
            and resource_attrs.get("namespace") == CHUTES_NAMESPACE
        )
        if not is_chute_log or "system:masters" in (spec.get("groups") or []):
            return SubjectAccessReviewResponse.no_opinion()

        name = resource_attrs.get("name", "")
        logger.info(
            "Authorization denied: pods/log for %s/%s by %s",
            CHUTES_NAMESPACE,
            name,
            spec.get("user"),
        )
        return SubjectAccessReviewResponse.denied(
            f"Log access denied for pod '{name}' in namespace '{CHUTES_NAMESPACE}'"
        )

    async def build_image_pin_patches(self, request: dict) -> List[dict]:
        """Build JSON Patch operations pinning a new Pod's images to their verified digest.

        Applies at Pod CREATE only: controller templates (Deployment, Job, CronJob)
        keep their tags, so each pod they create picks up the tag's current digest.
        Covers containers and init containers. An image that does not verify, or
        whose registry is not on the allow list, is left as written for the
        validating webhook to reject.
        """
        if (
            request.get("kind", {}).get("kind") != "Pod"
            or request.get("operation") != "CREATE"
        ):
            return []

        spec = (request.get("object") or {}).get("spec") or {}
        targets = [
            (f"/spec/{field}/{idx}/image", container.get("image", ""))
            for field in ("containers", "initContainers")
            for idx, container in enumerate(spec.get(field) or [])
        ]
        targets = [
            (path, image)
            for path, image in targets
            if image
            and not is_digest_pinned_reference(image)
            and self._registry_validator.is_registry_allowed(extract_registry(image))
        ]
        if not targets:
            return []

        images = sorted({image for _, image in targets})
        results = await asyncio.gather(
            *(self._cosign_validator.resolve_pinned_digest(image) for image in images),
            return_exceptions=True,
        )
        digests: Dict[str, str] = {}
        for image, result in zip(images, results):
            if isinstance(result, BaseException):
                logger.error("Digest pinning failed for %s: %s", image, result)
            elif result:
                digests[image] = result

        return [
            {
                "op": "replace",
                "path": path,
                "value": pin_to_digest(image, digests[image]),
            }
            for path, image in targets
            if image in digests
        ]


class AdmissionWebhookServer(WebServer):
    """Async web server for admission webhook."""

    body_hash_skip_paths = frozenset({"/authorize"})

    def __init__(self, config: AdmissionConfig):
        self.controller = AdmissionController(config)
        super().__init__(config)

    def _setup_routes(self):
        """Setup web routes."""
        self.app.add_api_route("/validate", self.handle_validate, methods=["POST"])
        self.app.add_api_route("/mutate", self.handle_mutate, methods=["POST"])
        self.app.add_api_route("/authorize", self.handle_authorize, methods=["POST"])
        self.app.add_api_route("/health", self.handle_health, methods=["GET"])
        self.app.add_api_route("/ready", self.handle_ready, methods=["GET"])

    async def handle_validate(self, request: Request) -> JSONResponse:
        """Handle validation webhook requests."""
        try:
            admission_review = await request.json()

            if not admission_review.get("request"):
                return JSONResponse(
                    content={"error": "Invalid admission review: missing request"},
                    status_code=400,
                )

            response = await self.controller.validate_admission(admission_review)
            return JSONResponse(content=response.model_dump(exclude_none=True))

        except json.JSONDecodeError as e:
            logger.error("Invalid JSON in request: %s", e)
            return JSONResponse(
                content={"error": "Invalid JSON"},
                status_code=400,
            )
        except Exception as e:
            logger.exception("Error handling validation request")

            uid = admission_review.get("request", {}).get("uid", "unknown")
            error_response = AdmissionReviewResponse(
                response=AdmissionResponseBody(
                    uid=uid,
                    allowed=False,
                    status=AdmissionStatus(message=f"Internal server error: {str(e)}"),
                )
            )
            return JSONResponse(content=error_response.model_dump(exclude_none=True))

    async def handle_mutate(self, request: Request) -> JSONResponse:
        """Handle mutation webhook requests.

        Currently applies:
        - Image digest pinning at Pod CREATE: each tag-only image that requires
          a signature is replaced with the digest cosign verified.
        - automountServiceAccountToken: false for all pods in chutes namespace
          (chute workloads have no reason to access the k8s API)
        - No privilege escalation and no capabilities beyond those the spec adds
          for the containers of a new Pod in chutes namespace
        - The user-workload.json seccomp profile for a new Pod in chutes namespace
        - The chute container's launch token, exchanged for one bound to this VM and read from
          a Secret, for a new Pod in chutes namespace (sek8s.launch_token); the Pod is denied when
          the token is refused or the exchange fails
        """
        try:
            request_data = await request.json()
            req = request_data.get("request", {})
            uid = req.get("uid", "unknown")
            namespace = req.get("namespace", "")
            operation = req.get("operation", "")
            kind = req.get("kind", {}).get("kind", "")

            image_pins = await self.controller.build_image_pin_patches(req)
            patches = list(image_pins)

            # automountServiceAccountToken is immutable on existing Pods.
            can_patch_sa_token = not (kind == "Pod" and operation != "CREATE")
            if namespace == "chutes" and can_patch_sa_token:
                patches.extend(self._build_sa_token_patches(req))

            if namespace == "chutes":
                patches.extend(self._build_privilege_patches(req))
                patches.extend(self._build_seccomp_patches(req))
                try:
                    patches.extend(
                        await self.controller.launch_tokens.build_patches(
                            req, image_pins
                        )
                    )
                except LaunchTokenRefused as refused:
                    denied = AdmissionReviewResponse(
                        response=AdmissionResponseBody(
                            uid=uid,
                            allowed=False,
                            status=AdmissionStatus(message=str(refused)),
                        )
                    )
                    return JSONResponse(content=denied.model_dump(exclude_none=True))

            patch_type: Optional[str] = None
            patch_data: Optional[str] = None
            if patches:
                patch_type = "JSONPatch"
                patch_data = base64.b64encode(json.dumps(patches).encode()).decode()
                logger.info(
                    "Mutating webhook: applied %d patch(es) for %s/%s",
                    len(patches),
                    namespace or "?",
                    req.get(
                        "name",
                        req.get("object", {})
                        .get("metadata", {})
                        .get("generateName", "?"),
                    ),
                )

            response = AdmissionReviewResponse(
                response=AdmissionResponseBody(
                    uid=uid,
                    allowed=True,
                    patchType=patch_type,
                    patch=patch_data,
                )
            )
            return JSONResponse(content=response.model_dump(exclude_none=True))
        except json.JSONDecodeError as e:
            logger.error("Invalid JSON in mutation request: %s", e)
            return JSONResponse(
                content={"error": "Invalid JSON"},
                status_code=400,
            )
        except Exception:
            logger.exception("Error handling mutation request")
            error_response = AdmissionReviewResponse(
                response=AdmissionResponseBody(uid="unknown", allowed=True)
            )
            return JSONResponse(content=error_response.model_dump(exclude_none=True))

    async def handle_authorize(self, request: Request) -> Response:
        """Handle authorization webhook requests (SubjectAccessReview).

        Uses orjson for parsing and a pre-serialized no_opinion response for
        the common path.  All decision logic lives in the controller's
        ``evaluate_authorization_raw``.
        """
        try:
            data = orjson.loads(await request.body())
            spec = data.get("spec") or {}
            attrs = spec.get("resourceAttributes")

            response = self.controller.evaluate_authorization_raw(spec, attrs)

            if not response.status.denied:
                return Response(content=_NO_OPINION_BODY, media_type="application/json")

            return JSONResponse(content=response.model_dump(exclude_none=True))

        except Exception:
            logger.exception("Error handling authorization request")
            denied = SubjectAccessReviewResponse.denied(
                "Authorization webhook internal error"
            )
            return JSONResponse(content=denied.model_dump(exclude_none=True))

    @staticmethod
    def _build_sa_token_patches(req: dict) -> list:
        """Build JSON Patch ops to set automountServiceAccountToken: false."""
        kind = req.get("kind", {}).get("kind", "")
        obj = req.get("object", {})

        if kind == "Pod":
            spec = obj.get("spec", {})
            if spec.get("automountServiceAccountToken") is not False:
                return [
                    {
                        "op": "add",
                        "path": "/spec/automountServiceAccountToken",
                        "value": False,
                    }
                ]
        elif kind in ("Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job"):
            template = obj.get("spec", {}).get("template", {})
            spec = template.get("spec", {})
            if spec.get("automountServiceAccountToken") is not False:
                return [
                    {
                        "op": "add",
                        "path": "/spec/template/spec/automountServiceAccountToken",
                        "value": False,
                    }
                ]
        elif kind == "CronJob":
            spec = (
                obj.get("spec", {})
                .get("jobTemplate", {})
                .get("template", {})
                .get("spec", {})
            )
            if spec.get("automountServiceAccountToken") is not False:
                return [
                    {
                        "op": "add",
                        "path": "/spec/jobTemplate/spec/template/spec/automountServiceAccountToken",
                        "value": False,
                    }
                ]

        return []

    @staticmethod
    def _build_privilege_patches(req: dict) -> list:
        """Build JSON Patch ops that take privileges away from a new chutes Pod's containers.

        Every container and init container gets allowPrivilegeEscalation: false and drops
        all capabilities; capabilities the spec adds are kept.

        Pod CREATE only: a container's securityContext is immutable afterwards, and the
        validating policy requires the result on the Pod.
        """
        if req.get("kind", {}).get("kind") != "Pod" or req.get("operation") != "CREATE":
            return []

        spec = (req.get("object") or {}).get("spec") or {}
        patches = []
        for field in ("containers", "initContainers"):
            for idx, container in enumerate(spec.get(field) or []):
                current = container.get("securityContext") or {}
                capabilities = dict(current.get("capabilities") or {})
                # The runtime treats only the word ALL as every capability.
                dropped = {str(cap).upper() for cap in capabilities.get("drop") or []}
                if "ALL" not in dropped:
                    capabilities["drop"] = ["ALL"]

                wanted = {
                    **current,
                    "allowPrivilegeEscalation": False,
                    "capabilities": capabilities,
                }
                if wanted != current:
                    patches.append(
                        {
                            "op": "add",
                            "path": f"/spec/{field}/{idx}/securityContext",
                            "value": wanted,
                        }
                    )
        return patches

    @staticmethod
    def _build_seccomp_patches(req: dict) -> list:
        """Build the JSON Patch op that sets a new chutes Pod's pod-level seccomp profile.

        Pod CREATE only, like the privilege patches. Whatever pod-level profile the spec sets is
        replaced; the validating policy refuses container-level profiles that differ.
        """
        if req.get("kind", {}).get("kind") != "Pod" or req.get("operation") != "CREATE":
            return []

        spec = (req.get("object") or {}).get("spec") or {}
        security_context = spec.get("securityContext")
        if not isinstance(security_context, dict):
            return [
                {
                    "op": "add",
                    "path": "/spec/securityContext",
                    "value": {"seccompProfile": dict(CHUTES_SECCOMP_PROFILE)},
                }
            ]
        if security_context.get("seccompProfile") == CHUTES_SECCOMP_PROFILE:
            return []
        return [
            {
                "op": "add",
                "path": "/spec/securityContext/seccompProfile",
                "value": dict(CHUTES_SECCOMP_PROFILE),
            }
        ]

    async def handle_health(self, request: Request) -> JSONResponse:
        """Health check endpoint."""
        health_status = await self.controller.health_check()
        status_code = 200 if health_status["healthy"] else 503
        return JSONResponse(content=health_status, status_code=status_code)

    async def handle_ready(self, request: Request) -> JSONResponse:
        """Readiness check endpoint."""
        # Simple readiness for now - could check OPA connection, etc.
        health_status = await self.controller.health_check()
        if health_status["healthy"]:
            return JSONResponse(content={"ready": True})
        else:
            return JSONResponse(content={"ready": False}, status_code=503)


def run():
    """Main entry point."""
    try:
        config = AdmissionConfig()

        if config.debug:
            logging.getLogger().setLevel(logging.DEBUG)
            logger.debug("Debug mode enabled")
            logger.debug("Configuration: %s", config.export_json())

        if not config.tls_cert_path or not config.tls_key_path:
            logger.warning("TLS certificates not configured, running in insecure mode")

        server = AdmissionWebhookServer(config)
        server.run()

    except Exception as e:
        logger.exception("Failed to start admission controller: %s", e)
        raise


if __name__ == "__main__":
    run()
