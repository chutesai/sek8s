import base64
import logging
from typing import Optional

from fastapi import HTTPException, Query, Request, status
from loguru import logger
from sek8s_common.constants import CHUTE_POD_IP_HEADER

from sek8s.config import AttestationServiceConfig
from sek8s.exceptions import (
    AttestationException,
    NonceError,
    NvmlException,
    WorkloadDigestError,
)
from sek8s.models import DeviceInfo
from sek8s.nonce import validate_quote_nonce
from sek8s.providers.base import QuoteProvider
from sek8s.providers.gpu import GpuDeviceProvider
from sek8s.providers.nvtrust import NvEvidenceProvider
from sek8s.responses import AttestationResponse, Workload
from sek8s.server import WebServer
from sek8s.workload.digest import bind_nonce
from sek8s.workload.runtime import caller_image_digest


def _normalize_gpu_ids(gpu_ids: Optional[list[str]]) -> Optional[list[str]]:
    """Expand comma-separated values so both repeated and CSV params work."""
    if not gpu_ids:
        return None

    normalized: list[str] = []
    for raw_value in gpu_ids:
        if not raw_value:
            continue
        normalized.extend(
            [value.strip() for value in raw_value.split(",") if value and value.strip()]
        )

    return normalized or None


class AttestationServer(WebServer):
    """Async web server for admission webhook."""

    config: AttestationServiceConfig

    def __init__(self, config: AttestationServiceConfig):
        super().__init__(config)
        self.config = config

    def _setup_routes(self):
        """Setup web routes."""
        self.app.add_api_route("/health", self.ping, methods=["GET"])
        self.app.add_api_route(
            "/attest",
            self.attest,
            methods=["GET"],
            response_model=AttestationResponse,
            response_model_exclude_none=True,
        )
        self.app.add_api_route("/devices", self.get_device_info, methods=["GET"])
        # Aliases onto one handler, not two formats: both return the same unqualified
        # base64 blob. /tdx/quote predates AMD support and its name is now a misnomer on
        # an SEV-SNP guest, but the proxy wildcards /server/{path} so it is externally
        # reachable and no caller can be ruled out. /quote is the name to prefer.
        self.app.add_api_route("/tdx/quote", self.get_quote, methods=["GET"])
        self.app.add_api_route("/quote", self.get_quote, methods=["GET"])
        self.app.add_api_route(
            "/nvtrust/evidence", self.get_nvtrust_evidence, methods=["GET"]
        )

    async def ping(self):
        return "pong"

    async def _quote_nonce(
        self, request: Request, nonce: str
    ) -> tuple[str, Optional[Workload]]:
        """The nonce a quote carries for this caller, and the workload it stands for.

        A request the proxy marked with a chute pod's address gets sha256(nonce ‖ image
        digest) of that pod's chute container; any other request gets its nonce as given.
        """
        pod_ip = request.headers.get(CHUTE_POD_IP_HEADER)
        if pod_ip is None:
            return nonce, None

        validate_quote_nonce(nonce)
        digest = await caller_image_digest(
            pod_ip,
            self.config.cri_list_socket,
            self.config.cri_list_timeout_seconds,
        )
        return bind_nonce(nonce, digest), Workload(image_digest=digest)

    async def attest(
        self,
        request: Request,
        nonce: str = Query(..., description="Nonce to include in the quote"),
        gpu_ids: Optional[list[str]] = Query(
            None,
            description="List of GPU IDs to use.  If not provided gets evidence for all devices.",
        ),
    ):
        try:
            gpu_ids = _normalize_gpu_ids(gpu_ids)
            quote_nonce, workload = await self._quote_nonce(request, nonce)
            quote_provider = QuoteProvider.create()
            with NvEvidenceProvider() as nvtrust_provider:
                quote_content = await quote_provider.get_quote(quote_nonce)
                nvtrust_evidence = await nvtrust_provider.get_evidence(
                    self.config.hostname, nonce, gpu_ids
                )

            encoded_quote = base64.b64encode(quote_content).decode("utf-8")
            return AttestationResponse(
                quote=encoded_quote,
                nvtrust_evidence=nvtrust_evidence,
                workload=workload,
            )

        except NonceError as e:
            logger.warning(f"Rejected attestation request with invalid nonce: {e}")
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
        except WorkloadDigestError as e:
            logger.warning(f"Rejected attestation request from a pod: {e}")
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
        except AttestationException as e:
            logger.error(f"Error generating attestation evidence: {e}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e)
            )
        except Exception as e:
            logger.error(
                f"Unexpected exception encountered generating attestaion data: {e}"
            )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Unexpected exception encountered generating attestaion data.",
            )

    async def get_device_info(
        self,
        gpu_ids: Optional[list[str]] = Query(
            None,
            description="List of GPU IDs to use.  If not provided gets all devices.",
        ),
    ) -> list[DeviceInfo]:
        try:
            gpu_ids = _normalize_gpu_ids(gpu_ids)
            gpu_provider = GpuDeviceProvider()
            device_info = gpu_provider.get_device_info(gpu_ids)

            return device_info
        except NvmlException as e:
            logger.error(f"Exception getting device info: {e}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to get device info.",
            )
        except Exception as e:
            logger.error(f"Unexpected exception encountered getting device info: {e}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Unexpected exception encountered getting device info.",
            )

    async def get_quote(
        self,
        request: Request,
        nonce: str = Query(..., description="Nonce to include in the quote"),
    ):
        """A nonce-bound quote as bare base64, with no indication of which TEE made it.

        As with /attest's ``quote``, the blob is unqualified: a TDX quote and an SEV-SNP
        report are told apart by their bytes.

        Intended for periodic health checks. Note what that can mean per platform: a TDX
        runtime quote carries RTMR3 and so can show drift since boot, whereas SEV-SNP has
        no runtime register -- its report repeats the launch measurement byte for byte, so
        polling it proves liveness, key possession and freshness, but NOT that nothing
        inside the guest changed.
        """
        try:
            quote_nonce, _ = await self._quote_nonce(request, nonce)
            provider = QuoteProvider.create()
            quote_content = await provider.get_quote(quote_nonce)

            return base64.b64encode(quote_content).decode("utf-8")
        except HTTPException:
            raise
        except NonceError as e:
            logger.warning(f"Rejected quote request with invalid nonce: {e}")
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
        except WorkloadDigestError as e:
            logger.warning(f"Rejected quote request from a pod: {e}")
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
        except Exception as e:
            logger.error(f"Unexpected error generating attestation evidence:{e}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Unexpected error generating attestation evidence.",
            )

    async def get_nvtrust_evidence(
        self,
        name: str = Query(
            None, description="Name of the node to include in the evidence"
        ),
        nonce: str = Query(None, description="Nonce to include in the evidence"),
        gpu_ids: Optional[list[str]] = Query(
            None,
            description="List of GPU IDs to use.  If not provided gets evidence for all devices.",
        ),
    ):
        try:
            gpu_ids = _normalize_gpu_ids(gpu_ids)
            with NvEvidenceProvider() as provider:
                evidence = await provider.get_evidence(name, nonce, gpu_ids)

            return evidence
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Unexpected error gathering GPU evidence:{e}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Unexpected error gathering GPU evidence.",
            )


def run():
    """Main entry point."""
    try:
        # Load configuration using Pydantic
        config = AttestationServiceConfig()

        # Setup logging level based on config
        if config.debug:
            logging.getLogger().setLevel(logging.DEBUG)
            logger.debug("Debug mode enabled")
            logger.debug("Configuration: %s", config.export_json())

        # Validate required TLS configuration
        if not config.tls_cert_path or not config.tls_key_path:
            logger.warning("TLS certificates not configured, running in insecure mode")

        # Create and run server
        server = AttestationServer(config)
        server.run()

    except Exception as e:
        logger.exception("Failed to start Attestation service: %s", e)
        raise


if __name__ == "__main__":
    run()
