"""The unix socket a server listens on, with and without a configured mode.

With ``uds_mode`` the server binds the socket itself with those permission bits and gives
uvicorn the descriptor; without it uvicorn binds the path as before.
"""

import os
import socket
import stat

import pytest
from pydantic import ValidationError
from sek8s_common.config import ServerConfig
from sek8s_common.server import WebServer


class _Server(WebServer):
    def _setup_routes(self):
        self.app.add_api_route("/health", lambda: "ok", methods=["GET"])


def _config(path, mode=None):
    kwargs = {"uds_path": path}
    if mode is not None:
        kwargs["UDS_MODE"] = mode
    return ServerConfig(**kwargs)


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_without_a_mode_uvicorn_binds_the_path(tmp_path):
    path = tmp_path / "server.sock"

    kwargs = _Server(_config(path))._uvicorn_kwargs()

    assert kwargs["uds"] == path
    assert "fd" not in kwargs
    assert not path.exists()


@pytest.mark.parametrize("mode, bits", [("0660", 0o660), ("600", 0o600)])
def test_socket_is_bound_with_the_configured_mode(tmp_path, mode, bits):
    path = tmp_path / "server.sock"
    server = _Server(_config(path, mode))

    kwargs = server._uvicorn_kwargs()

    assert "uds" not in kwargs
    assert kwargs["fd"] == server._uds_socket.fileno()
    assert stat.S_ISSOCK(os.stat(path).st_mode)
    assert _mode(path) == bits
    assert server._uds_socket.getsockname() == str(path)
    server._uds_socket.close()


def test_binding_leaves_the_process_umask_as_it_was(tmp_path):
    before = os.umask(0o022)
    try:
        server = _Server(_config(tmp_path / "server.sock", "0660"))
        server._uvicorn_kwargs()
        server._uds_socket.close()
        assert os.umask(0o022) == 0o022
    finally:
        os.umask(before)


def test_socket_left_by_an_earlier_run_is_replaced(tmp_path):
    path = tmp_path / "server.sock"
    earlier = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    earlier.bind(str(path))
    earlier.close()
    server = _Server(_config(path, "0660"))

    server._uvicorn_kwargs()

    assert _mode(path) == 0o660
    server._uds_socket.close()


def test_path_that_is_not_a_socket_is_left_alone(tmp_path):
    path = tmp_path / "server.sock"
    path.write_text("not a socket")

    with pytest.raises(OSError):
        _Server(_config(path, "0660"))._uvicorn_kwargs()

    assert path.read_text() == "not a socket"


@pytest.mark.parametrize("mode", ["", "rw", "0999", "06600", "660 "])
def test_mode_that_is_not_octal_permission_bits_is_refused(tmp_path, mode):
    with pytest.raises(ValidationError):
        _config(tmp_path / "server.sock", mode)
