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
from sek8s.workload.runtime import caller_workload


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

    async def ping(self):
        return "pong"

    async def _caller(
        self, request: Request, gpu_ids: Optional[list[str]]
    ) -> tuple[Optional[Workload], Optional[list[str]]]:
        """The workload a caller stands for and the GPUs its evidence covers.

        A request the proxy marked with a chute pod's address is that pod's chute container:
        its image digest, chute, launch config, and exactly the GPUs the runtime gave it, which
        no other chute container may also hold. Any other request has no workload and gets the
        GPUs it asked for (every GPU by default).
        """
        pod_ip = request.headers.get(CHUTE_POD_IP_HEADER)
        if pod_ip is None:
            return None, gpu_ids

        caller = await caller_workload(
            pod_ip,
            self.config.cri_list_socket,
            self.config.cri_list_timeout_seconds,
        )
        workload = Workload(
            image_digest=caller.image_digest,
            chute_id=caller.chute_id,
            config_id=caller.config_id,
        )
        return workload, caller.gpus

    async def attest(
        self,
        request: Request,
        nonce: str = Query(..., description="Nonce to include in the quote"),
        gpu_ids: Optional[list[str]] = Query(
            None,
            description="GPU IDs to use; every GPU when omitted. Ignored for a chute pod, "
            "whose evidence covers exactly its own GPUs.",
        ),
    ):
        try:
            validate_quote_nonce(nonce)
            workload, gpus = await self._caller(request, _normalize_gpu_ids(gpu_ids))
            # Evidence first: the quote binds the exact evidence strings returned with it.
            with NvEvidenceProvider(
                self.config.nvevidence_timeout_seconds
            ) as nvtrust_provider:
                evidence = await nvtrust_provider.get_evidence(
                    self.config.hostname, nonce, gpus
                )
            quote_nonce = bind_nonce(nonce, workload, evidence.gpu, evidence.nvswitch)
            quote_content = await QuoteProvider.create().get_quote(quote_nonce)

            encoded_quote = base64.b64encode(quote_content).decode("utf-8")
            return AttestationResponse(
                quote=encoded_quote,
                gpu_evidence=evidence.gpu,
                nvswitch_evidence=evidence.nvswitch,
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
        request: Request,
        gpu_ids: Optional[list[str]] = Query(
            None,
            description="GPU IDs to describe; every GPU when omitted. Ignored for a chute pod, "
            "which is described its own GPUs.",
        ),
    ) -> list[DeviceInfo]:
        try:
            _, gpu_ids = await self._caller(request, _normalize_gpu_ids(gpu_ids))
            gpu_provider = GpuDeviceProvider()
            device_info = gpu_provider.get_device_info(gpu_ids)

            return device_info
        except WorkloadDigestError as e:
            logger.warning(f"Rejected device info request from a pod: {e}")
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(e))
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
