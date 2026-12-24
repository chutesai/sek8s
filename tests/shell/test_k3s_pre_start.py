"""k3s-pre-start.sh starts k3s only with Secrets encryption and the authorization chain.

The script has fixed paths, so the test runs a copy with each one replaced by a path under
tmp_path. `hostname` and `ip` are stubbed and the public IP lookup is off, so only the generated
k3s config is under test.
"""

import pytest
from conftest import REPO

SCRIPT = REPO / "ansible/guest/roles/k3s/files/k3s-pre-start.sh"

IP_STUB = 'echo "    inet 10.0.0.5/24 brd 10.0.0.255 scope global eth0"\n'

# Replaced in this order; /etc/rancher/k3s goes last because it is the only prefix among them.
PATHS = {
    "/etc/admission-controller/authorization-config.yaml": "authorization-config.yaml",
    "/run/chutes/k3s-encryption-config.yaml": "k3s-encryption-config.yaml",
    "/run/chutes/guest-address": "guest-address",
    "/run/rancher/k3s/registries.yaml": "registries.yaml",
    "/var/log/k3s-pre-start.log": "pre-start.log",
    "/etc/rancher/k3s": "k3s",
}
INPUTS = {
    "authz": "authorization-config.yaml",
    "encryption": "k3s-encryption-config.yaml",
    "registries": "registries.yaml",
}


def test_every_replaced_path_is_in_the_script():
    """A renamed path would leave the copy reading the real one and the tests testing nothing."""
    text = SCRIPT.read_text()
    for path in PATHS:
        assert path in text, path


@pytest.fixture
def pre_start(shell):
    shell.stub("hostname", "echo node1\n")
    shell.stub("ip", IP_STUB)
    text = SCRIPT.read_text()
    for path, name in PATHS.items():
        text = text.replace(path, str(shell.tmp / name))
    copy = shell.tmp / "k3s-pre-start.sh"
    copy.write_text(text)
    for name in INPUTS.values():
        (shell.tmp / name).write_text("placeholder\n")

    def _run(missing=(), include_public_ip="false"):
        for key in missing:
            (shell.tmp / INPUTS[key]).unlink()
        result = shell.run(str(copy), env={"INCLUDE_PUBLIC_IP": include_public_ip})
        config = shell.tmp / "k3s" / "config.yaml"
        return result, config.read_text() if config.exists() else ""

    _run.tmp = shell.tmp
    return _run


def test_config_passes_encryption_and_the_authorization_config(pre_start):
    result, config = pre_start()

    assert result.returncode == 0, result.stderr
    authz = pre_start.tmp / INPUTS["authz"]
    encryption = pre_start.tmp / INPUTS["encryption"]
    assert f'"authorization-config={authz}"' in config
    assert f'"encryption-provider-config={encryption}"' in config
    # The chain comes from the file alone; a mode flag alongside it would make kube-apiserver
    # refuse to start, and on its own would leave out the webhook's failure policy.
    assert "authorization-mode" not in config
    assert "authorization-webhook" not in config


@pytest.mark.parametrize("missing", ["authz", "encryption"])
def test_k3s_is_not_configured_without_the_required_file(pre_start, missing):
    result, config = pre_start(missing=[missing])

    assert result.returncode != 0
    assert "kube-apiserver-arg" not in config
    assert "authorization" not in config


def test_the_node_address_is_the_one_the_initramfs_checked(pre_start):
    """Not the first global address on an interface, which netplan could have added."""
    (pre_start.tmp / "guest-address").write_text("10.10.0.9/24\n")

    result, config = pre_start()

    assert result.returncode == 0, result.stderr
    assert "10.10.0.9" in config
    assert "10.0.0.5" not in config


def test_without_a_record_the_node_address_is_detected(pre_start):
    result, config = pre_start()

    assert result.returncode == 0, result.stderr
    assert "10.0.0.5" in config


def test_falls_back_to_local_ip_when_public_ip_lookup_fails(pre_start, shell):
    """Under set -e, a failing public IP lookup must fall back to local IP."""
    shell.stub("curl", "exit 1\n")

    result, config = pre_start(include_public_ip="true")

    assert result.returncode == 0, result.stderr
    assert "node-external-ip: 10.0.0.5" in config
    assert "advertise-address: 10.0.0.5" in config
