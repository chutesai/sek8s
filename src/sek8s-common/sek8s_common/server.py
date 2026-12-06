import hashlib
import os
import socket
import ssl
import stat
from abc import abstractmethod
from typing import FrozenSet, Optional

import uvicorn
from fastapi import FastAPI
from fastapi.applications import AppType
from fastapi.responses import ORJSONResponse
from loguru import logger
from sek8s_common.config import ServerConfig
from sek8s_common.log_config import configure_logging
from starlette.requests import Request
from starlette.types import Lifespan


class WebServer:
    """Async web server for admission webhook using FastAPI."""

    def __init__(
        self, config: ServerConfig, lifespan: Optional[Lifespan[AppType]] = None
    ):
        self.config = config
        # Install the hardened sink here rather than in each entrypoint. The guest
        # journals are miner-readable over the status API, so a service that misses
        # this runs on loguru's default handler and renders local variable values
        # inside tracebacks. Every service builds one of these before it serves —
        # whether it then calls run() or serve() — so this is the one place that
        # cannot be forgotten.
        configure_logging(config.debug)
        self.app = FastAPI(
            debug=config.debug, default_response_class=ORJSONResponse, lifespan=lifespan  # type: ignore[arg-type]
        )
        self._add_body_sha256_middleware()
        self._setup_routes()

    body_hash_skip_paths: FrozenSet[str] = frozenset()
    """Paths to skip body SHA256 hashing for (set by subclasses)."""

    def _add_body_sha256_middleware(self) -> None:
        """Set request.state.body_sha256 for POST/PUT/PATCH so authorize() can verify payload signatures."""
        skip = self.body_hash_skip_paths

        @self.app.middleware("http")
        async def add_body_sha256(request: Request, call_next):
            if (
                request.method in ("POST", "PUT", "PATCH")
                and request.url.path not in skip
            ):
                body = await request.body()
                request.state.body_sha256 = (
                    hashlib.sha256(body).hexdigest() if body else None
                )
            else:
                request.state.body_sha256 = None
            return await call_next(request)

    @abstractmethod
    def _setup_routes(self):
        """
        Setup web routes.
        Example:
        self.app.add_api_route('/route', self.handle_route, methods=["GET"])
        """
        raise NotImplementedError()

    def _uvicorn_kwargs(self) -> dict:
        """Translate this server's ServerConfig into uvicorn keyword arguments.

        Single source of truth for socket binding and TLS/mTLS wiring, shared by
        both run() (blocking) and serve() (async). Anything that hosts this
        server — including a process running several servers concurrently on
        different ports — must go through here so no config option can be
        silently dropped or drift out of sync.
        """
        uvicorn_kwargs: dict = {
            "log_level": "debug" if self.config.debug else "info",
            # The client address is the connection's peer, never X-Forwarded-For / X-Real-IP:
            # the attestation proxy's internal port names the calling pod by it.
            "proxy_headers": False,
        }

        if self.config.uds_path:
            logger.info(f"Starting server on Unix socket {self.config.uds_path}")
            if self.config.uds_mode:
                uvicorn_kwargs["fd"] = self._bind_uds().fileno()
            else:
                uvicorn_kwargs["uds"] = self.config.uds_path
            return uvicorn_kwargs

        logger.info(f"Starting server on {self.config.bind_address}:{self.config.port}")
        uvicorn_kwargs["host"] = self.config.bind_address
        uvicorn_kwargs["port"] = self.config.port

        if self.config.tls_cert_path and self.config.tls_key_path:
            uvicorn_kwargs["ssl_certfile"] = self.config.tls_cert_path
            uvicorn_kwargs["ssl_keyfile"] = self.config.tls_key_path
            logger.info("TLS enabled")

            if self.config.mtls_required:
                if not self.config.client_ca_path or not os.path.exists(
                    self.config.client_ca_path
                ):
                    raise ValueError(
                        f"mTLS requires valid client CA certificate: {self.config.client_ca_path}"
                    )

                uvicorn_kwargs["ssl_cert_reqs"] = ssl.CERT_REQUIRED
                uvicorn_kwargs["ssl_ca_certs"] = self.config.client_ca_path
                logger.info(f"mTLS enabled with CA: {self.config.client_ca_path}")
            else:
                logger.info("mTLS disabled - no client certificate verification")
        elif self.config.require_tls:
            raise ValueError("TLS certificate and key are required for TCP connections")
        else:
            logger.warning(
                "Starting server without TLS; intended for controlled environments only"
            )

        return uvicorn_kwargs

    def _bind_uds(self) -> socket.socket:
        """Bind the unix socket with the configured mode and return it.

        uvicorn gives a socket it binds itself a fixed mode, so a server with ``uds_mode``
        binds its own and hands uvicorn the descriptor. The mode is applied through the
        umask, so the socket never exists with wider permissions.
        """
        path = str(self.config.uds_path)
        mode = int(str(self.config.uds_mode), 8)
        # A socket left by an earlier run; anything else at the path makes bind fail.
        if os.path.lexists(path) and stat.S_ISSOCK(os.lstat(path).st_mode):
            os.unlink(path)

        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        previous = os.umask(0o777 & ~mode)
        try:
            sock.bind(path)
        finally:
            os.umask(previous)
        # Kept for the life of the server: uvicorn duplicates the descriptor it is given.
        self._uds_socket = sock
        return sock

    def run(self):
        """Run the server (blocking). For a single server owning the process."""
        uvicorn.run(self.app, **self._uvicorn_kwargs())

    async def serve(self):
        """Run the server on the current asyncio event loop.

        Use this instead of run() when several servers must share one event loop
        (e.g. the attestation proxy's internal + external ports). Honours exactly
        the same config as run() via _uvicorn_kwargs(), so every server gets its
        full TLS/mTLS settings — nothing is reimplemented per call site.
        """
        server = uvicorn.Server(uvicorn.Config(self.app, **self._uvicorn_kwargs()))
        await server.serve()
