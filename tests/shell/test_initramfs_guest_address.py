"""The initramfs accepts a guest address only in private space clear of the cluster ranges.

The address comes from the host-written config volume. The chute egress NetworkPolicy blocks
private address space only, so the node is out of a chute's reach only when its address is
private; and an address inside the pod or service CIDR would break routing in the cluster.
"""

import ipaddress
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from chutes_cvm.guest.config import (
    CHUTE_EGRESS_BLOCKED_NETWORKS,
    GUEST_CLUSTER_NETWORKS,
)

REPO = Path(__file__).resolve().parents[2]
COMMON = (
    REPO / "ansible/guest/roles/prepare-boot-image/files/initramfs/init-premount-common"
)

SHELLS = [s for s in (["bash"], ["busybox", "sh"], ["dash"]) if shutil.which(s[0])]


def _functions() -> str:
    """The address-check globals and functions, without the script's own sourcing."""
    text = COMMON.read_text()
    start = text.index('GUEST_PRIVATE_CIDRS="')
    end = text.index("setup_network() {")
    return text[start:end]


def _allowed(shell, address) -> bool:
    script = _functions() + f'\nguest_address_allowed "{address}"\n'
    return subprocess.run([*shell, "-c", script], capture_output=True).returncode == 0


@pytest.mark.parametrize("shell", SHELLS, ids=lambda s: s[0])
@pytest.mark.parametrize(
    "address",
    [
        "192.168.100.2/24",
        "10.0.2.15/24",
        "10.44.0.2/16",
        "172.16.5.2/24",
        "172.31.255.2/24",
        "100.64.5.2/24",
        "169.254.10.2/24",
    ],
)
def test_private_addresses_are_allowed(shell, address):
    assert _allowed(shell, address)


@pytest.mark.parametrize("shell", SHELLS, ids=lambda s: s[0])
@pytest.mark.parametrize(
    "address",
    [
        "10.42.0.5/24",  # in the pod CIDR
        "10.43.0.5/24",  # in the service CIDR
        "10.0.0.5/8",  # network covers both cluster ranges
        "10.40.0.5/14",  # network covers the pod CIDR
        "203.0.113.5/24",  # public
        "172.32.0.5/24",  # just past 172.16.0.0/12
        "8.8.8.8/32",
        "192.168.100.2",  # no prefix
        "192.168.100.2/33",
        "192.168.100.256/24",
        "192.168.010.2/24",  # leading zero
        "192.168.100/24",
        "not-an-ip/24",
        "",
    ],
)
def test_other_addresses_are_refused(shell, address):
    assert not _allowed(shell, address)


def test_cidr_lists_match_the_image_and_launch_config():
    text = COMMON.read_text()

    def shell_list(name):
        value = re.search(rf'^{name}="([^"]*)"', text, re.M).group(1)
        return {ipaddress.ip_network(n) for n in value.split()}

    group_vars = yaml.safe_load(
        (REPO / "ansible/guest/playbooks/group_vars/all.yml").read_text()
    )

    assert shell_list("GUEST_PRIVATE_CIDRS") == set(CHUTE_EGRESS_BLOCKED_NETWORKS)
    assert shell_list("GUEST_CLUSTER_CIDRS") == {
        ipaddress.ip_network(group_vars["cluster_cidr"]),
        ipaddress.ip_network(group_vars["service_cidr"]),
    }
    assert shell_list("GUEST_CLUSTER_CIDRS") == set(GUEST_CLUSTER_NETWORKS)


def test_cluster_ranges_lie_inside_the_private_ranges():
    for cluster in GUEST_CLUSTER_NETWORKS:
        assert any(cluster.subnet_of(b) for b in CHUTE_EGRESS_BLOCKED_NETWORKS)


def _setup_network(tmp_path, address):
    """Run setup_network against a network-config.yaml, with a fail-open handle_failure (as on a
    debug build) and the system commands stubbed; return (exit code, poweroff called, the
    recorded address or None).
    """
    cfg = tmp_path / "tdx-config"
    cfg.mkdir()
    (cfg / "network-config.yaml").write_text(
        "network:\n  ethernets:\n    enp0s3:\n      addresses:\n"
        f"        - {address}\n      routes:\n        - to: default\n"
        "          via: 192.168.100.1\n"
    )
    record = tmp_path / "poweroff"
    text = COMMON.read_text()
    start, end = text.index('GUEST_PRIVATE_CIDRS="'), text.index("read_vm_name() {")
    functions = text[start:end]
    functions = functions.replace("/run/tdx-config", str(cfg))
    recorded = tmp_path / "guest-address"
    functions = functions.replace("/run/chutes/guest-address", str(recorded))
    script = f"""
log_begin_msg() {{ :; }}; log_end_msg() {{ :; }}; log_failure_msg() {{ :; }}
handle_failure() {{ :; }}
ls() {{ echo enp0s3; }}; modprobe() {{ :; }}; sleep() {{ :; }}; ip() {{ :; }}
poweroff() {{ echo called > {record}; }}
{functions}
setup_network
"""
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    address = recorded.read_text() if recorded.exists() else None
    return result.returncode, record.exists(), address


def test_refused_address_powers_off_even_with_a_fail_open_handler(tmp_path):
    rc, powered_off, recorded = _setup_network(tmp_path, "10.42.0.5/24")

    assert powered_off
    assert rc != 0
    assert recorded is None


def test_allowed_address_does_not_power_off(tmp_path):
    _, powered_off, recorded = _setup_network(tmp_path, "192.168.100.2/24")

    assert not powered_off
    # The root filesystem requires netplan's address to be exactly this one.
    assert recorded == "192.168.100.2/24\n"
