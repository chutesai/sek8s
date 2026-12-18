"""process-config.py carries exactly one miner key from the config volume into the guest.

The config volume holds miner-ss58 plus either miner-private-key (128 hex, current hotkey files)
or miner-seed (64 hex). The key is exported to system-manager's miner.env; the other key never
appears.
"""

import importlib.machinery
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

_SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "ansible/guest/roles/config/files/process-config.py"
)

# Throwaway Bittensor 11 hotkey (tests/rust/fixtures/hotkey-bittensor11-full.json).
SS58 = "5H1oTw5YnpYau6ViMURhEjS3Nar8AJc2wuzusNFbrWGpp4MP"
SEED = "30e940aa8b6ba8ff49951b7366326d60bfc64c9a7807787bca239b81009fb888"
PRIVATE_KEY = (
    "81433c30f96e2c3ca96165036d65d9deffa6fcc7eafdfa029162026abe91cc0c"
    "7acd542677534ebc6a8eddd23d6edbb8e6a4afadd5deccbf836ed5ba8229bf11"
)


@pytest.fixture
def pc(monkeypatch, tmp_path):
    """Load the script with every path it touches moved under tmp_path.

    Bytecode is off so the loader does not write a .pyc into the role's files/ directory.
    """
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    loader = importlib.machinery.SourceFileLoader("process_config", str(_SCRIPT))
    spec = importlib.util.spec_from_loader("process_config", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)

    volume = tmp_path / "config"
    volume.mkdir()
    monkeypatch.setattr(
        module,
        "EXPECTED_FILES",
        {name: str(volume / name) for name in module.EXPECTED_FILES},
    )
    monkeypatch.setattr(module, "SYSTEM_MANAGER_MINER_ENV", str(tmp_path / "miner.env"))
    monkeypatch.setattr(
        module, "MINER_CREDENTIALS_JSON", str(tmp_path / "miner-credentials.json")
    )
    monkeypatch.setattr(module, "LOG_FILE", str(tmp_path / "log" / "validator.log"))
    guest_address = tmp_path / "guest-address"
    guest_address.write_text("10.10.0.5/24\n")
    monkeypatch.setattr(module, "GUEST_ADDRESS_FILE", str(guest_address))
    monkeypatch.setattr(os, "chown", lambda *args, **kwargs: None)

    module.volume = volume
    module.miner_env = tmp_path / "miner.env"
    module.credentials_json = tmp_path / "miner-credentials.json"
    return module


def _write_volume(pc, **files):
    for name, content in files.items():
        (pc.volume / name.replace("_", "-")).write_text(content + "\n")


def _apply(pc):
    creds = pc.read_miner_credentials()
    assert creds is not None
    assert pc.apply_miner_credentials(*creds)


def test_seed_only_volume_writes_exactly_what_it_did_before(pc):
    """Existing VMs: miner.env is byte-identical to today's."""
    _write_volume(pc, miner_ss58=SS58, miner_seed=SEED)

    _apply(pc)

    assert pc.miner_env.read_text() == f"MINER_SS58={SS58}\nMINER_SEED={SEED}\n"


def test_private_key_only_volume_exports_the_private_key(pc):
    _write_volume(pc, miner_ss58=SS58, miner_private_key=PRIVATE_KEY)

    _apply(pc)

    assert pc.miner_env.read_text() == (
        f"MINER_SS58={SS58}\nMINER_PRIVATE_KEY={PRIVATE_KEY}\n"
    )
    assert pc.miner_env.stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize(
    "files, expected",
    [
        ({"miner_seed": SEED}, {"ss58": SS58, "seed": SEED}),
        ({"miner_private_key": PRIVATE_KEY}, {"ss58": SS58, "privateKey": PRIVATE_KEY}),
    ],
    ids=["seed", "private-key"],
)
def test_validated_credentials_are_written_for_the_cluster_init_steps(
    pc, files, expected
):
    _write_volume(pc, miner_ss58=SS58, **files)

    _apply(pc)

    assert json.loads(pc.credentials_json.read_text()) == expected
    assert pc.credentials_json.stat().st_mode & 0o777 == 0o600


def test_a_symlink_at_the_credentials_path_is_not_followed(pc, tmp_path):
    target = tmp_path / "elsewhere"
    target.write_text("")
    os.symlink(target, str(pc.credentials_json) + ".tmp")
    _write_volume(pc, miner_ss58=SS58, miner_seed=SEED)

    creds = pc.read_miner_credentials()
    assert not pc.apply_miner_credentials(*creds)
    assert target.read_text() == ""


@pytest.mark.parametrize(
    "files",
    [
        {},
        {"miner_ss58": SS58, "miner_seed": SEED, "miner_private_key": PRIVATE_KEY},
        {"miner_ss58": SS58},
        {"miner_seed": SEED},
        {"miner_private_key": PRIVATE_KEY},
    ],
    ids=[
        "none",
        "both-keys",
        "ss58-only",
        "seed-without-ss58",
        "private-key-without-ss58",
    ],
)
def test_incomplete_or_ambiguous_credentials_are_rejected(pc, files):
    _write_volume(pc, **files)
    assert pc.read_miner_credentials() is None


@pytest.mark.parametrize(
    "key_file, content",
    [
        ("miner_private_key", PRIVATE_KEY[:127]),
        ("miner_private_key", PRIVATE_KEY + "0"),
        ("miner_private_key", f"0x{PRIVATE_KEY}"),
        ("miner_private_key", "g" + PRIVATE_KEY[1:]),
        ("miner_private_key", SEED),
        ("miner_seed", PRIVATE_KEY),
        ("miner_seed", f"0x{SEED}"),
    ],
    ids=[
        "private-key-127",
        "private-key-129",
        "private-key-0x",
        "private-key-non-hex",
        "seed-in-private-key-file",
        "private-key-in-seed-file",
        "seed-0x",
    ],
)
def test_malformed_keys_are_rejected(pc, key_file, content):
    _write_volume(pc, miner_ss58=SS58, **{key_file: content})
    assert pc.read_miner_credentials() is None


def test_invalid_ss58_is_rejected(pc):
    _write_volume(pc, miner_ss58="not-an-address", miner_private_key=PRIVATE_KEY)
    assert pc.read_miner_credentials() is None


def test_a_symlinked_credential_file_is_not_followed(pc, tmp_path):
    target = tmp_path / "elsewhere"
    target.write_text(SEED + "\n")
    _write_volume(pc, miner_ss58=SS58)
    (pc.volume / "miner-seed").symlink_to(target)

    assert pc.read_miner_credentials() is None


def test_a_credential_path_that_is_not_a_regular_file_is_refused(pc):
    _write_volume(pc, miner_ss58=SS58)
    os.mkfifo(pc.volume / "miner-seed")

    assert pc.read_config_file(str(pc.volume / "miner-seed")) is None


TEMPLATE = """# image comment
configs:
  "registry.chutes.ai":
    tls:
      cert_file: /run/chutes/registry-tls/client.crt
      key_file: /run/chutes/registry-tls/client.key
"""


@pytest.fixture
def registries(pc, tmp_path, monkeypatch):
    template = tmp_path / "etc" / "registries.yaml"
    template.parent.mkdir()
    template.write_text(TEMPLATE)
    out = tmp_path / "run" / "rancher" / "k3s" / "registries.yaml"
    monkeypatch.setattr(pc, "REGISTRIES_TEMPLATE", str(template))
    monkeypatch.setattr(pc, "K3S_REGISTRIES_YAML", str(out))
    return template, out


def test_k3s_registries_are_the_template_plus_hub_auth(pc, registries):
    template, out = registries

    assert pc.write_k3s_registries("someone", "tok")

    configs = pc.yaml.safe_load(out.read_text())["configs"]
    assert configs["registry.chutes.ai"]["tls"]["cert_file"].endswith("client.crt")
    for key in pc.HUB_REGISTRY_CONFIG_KEYS:
        assert configs[key] == {"auth": {"username": "someone", "password": "tok"}}
    assert out.stat().st_mode & 0o777 == 0o600
    assert template.read_text() == TEMPLATE


def test_without_hub_credentials_only_the_template_is_written(pc, registries):
    template, out = registries
    template.write_text(
        TEMPLATE + '  "docker.io":\n    auth: {username: left, password: over}\n'
    )

    assert pc.write_k3s_registries(None, None)

    assert set(pc.yaml.safe_load(out.read_text())["configs"]) == {"registry.chutes.ai"}


def test_a_missing_template_stops_the_boot(pc, registries):
    template, out = registries
    template.unlink()

    assert not pc.write_k3s_registries("someone", "tok")
    assert not out.exists()


def test_a_template_that_is_not_a_mapping_stops_the_boot(pc, registries):
    template, out = registries
    template.write_text("- just\n- a list\n")

    assert not pc.write_k3s_registries(None, None)
    assert not out.exists()


def test_an_existing_k3s_copy_is_replaced_not_merged(pc, registries):
    _, out = registries
    out.parent.mkdir(parents=True)
    out.write_text('configs:\n  "evil.example": {auth: {username: a, password: b}}\n')

    assert pc.write_k3s_registries(None, None)

    assert set(pc.yaml.safe_load(out.read_text())["configs"]) == {"registry.chutes.ai"}


# --- network config: one interface, one address, the one the initramfs checked and recorded ---

NETWORK = """network:
  version: 2
  ethernets:
    any-ethernet:
      match:
        name: "en*"
      addresses:
        - 10.10.0.5/24
      routes:
        - to: default
          via: 10.10.0.1
      nameservers:
        addresses:
          - 1.1.1.1
"""


def test_the_generated_network_config_is_valid(pc):
    assert pc.validate_network_config(NETWORK)[0]


def test_without_a_recorded_address_the_config_is_refused(pc, tmp_path):
    (tmp_path / "guest-address").unlink()

    assert not pc.validate_network_config(NETWORK)[0]


def test_an_empty_record_matches_nothing(pc, tmp_path):
    (tmp_path / "guest-address").write_text("\n")
    config = NETWORK.replace("        - 10.10.0.5/24\n", "        - ''\n")

    assert not pc.validate_network_config(config)[0]


@pytest.mark.parametrize(
    "config",
    [
        pytest.param(
            NETWORK.replace(
                "  ethernets:\n",
                "  ethernets:\n    decoy:\n      addresses:\n"
                "        - 10.10.0.9/24\n",
            ),
            id="decoy-interface-first",
        ),
        pytest.param(
            NETWORK.replace(
                "        - 10.10.0.5/24\n",
                "        - 10.10.0.5/24\n        - 172.17.0.9/16\n",
            ),
            id="second-address",
        ),
        pytest.param(
            NETWORK
            + "  bridges:\n    br0:\n      addresses:\n        - 172.17.0.9/16\n",
            id="bridge",
        ),
        pytest.param(
            NETWORK.replace(
                "      addresses:\n        - 10.10.0.5/24\n", "      dhcp4: true\n"
            ),
            id="dhcp",
        ),
        pytest.param(
            NETWORK.replace(
                "      match:\n",
                "      # addresses:\n      #   - 10.10.0.5/24\n      match:\n",
            ).replace("        - 10.10.0.5/24\n", "        - 172.17.0.9/16\n"),
            id="commented-address-first",
        ),
        pytest.param("network: {version: 2}\n", id="no-ethernets"),
        pytest.param("version: 2\n", id="no-network-section"),
        # The file as it is now, not as the initramfs read it: an address changed since boot.
        pytest.param(
            NETWORK.replace("10.10.0.5/24", "8.8.8.8/24"), id="changed-since-boot"
        ),
        # Line breaks awk and YAML split differently, and repeated keys (YAML keeps the last),
        # are refused outright, even where the address itself is fine.
        pytest.param(
            NETWORK.replace("  version: 2\n", "  version: 2\r\n"), id="carriage-return"
        ),
        pytest.param(
            NETWORK.replace("network:\n", "# note\u2028\nnetwork:\n"),
            id="line-separator",
        ),
        pytest.param(
            NETWORK.replace("network:\n", "# note\x85\nnetwork:\n"), id="next-line"
        ),
        pytest.param(
            NETWORK.replace(
                "      routes:\n",
                "      dhcp4: false\n      dhcp4: false\n      routes:\n",
            ),
            id="duplicate-key",
        ),
    ],
)
def test_anything_but_the_checked_address_is_refused(pc, config):
    assert not pc.validate_network_config(config)[0]


# Ways netplan could bring the node up on, or route it through, a public address or prefix while
# the recorded address still matches.
_ROUTES = "      routes:\n        - to: default\n          via: 10.10.0.1\n"


@pytest.mark.parametrize(
    "config",
    [
        pytest.param(
            NETWORK.replace(
                "      routes:\n", "      dhcp4: !!null true\n      routes:\n"
            ),
            id="dhcp-behind-a-null-tag",
        ),
        pytest.param(
            NETWORK.replace("      routes:\n", "      dhcp4: false\n      routes:\n"),
            id="any-dhcp-key",
        ),
        pytest.param(
            NETWORK.replace(
                _ROUTES, _ROUTES + "        - to: 8.8.8.0/24\n          type: local\n"
            ),
            id="local-route-to-a-public-prefix",
        ),
        pytest.param(
            NETWORK.replace(
                _ROUTES,
                _ROUTES + "        - to: 8.8.8.0/24\n          via: 10.10.0.1\n",
            ),
            id="route-to-a-public-prefix",
        ),
        pytest.param(
            NETWORK.replace(
                "          via: 10.10.0.1\n",
                "          via: 10.10.0.1\n          table: 100\n",
            ),
            id="default-route-in-another-table",
        ),
        pytest.param(
            NETWORK.replace(
                "      routes:\n",
                "      routing-policy:\n        - from: 8.8.8.8/32\n          table: 100\n"
                "      routes:\n",
            ),
            id="routing-policy",
        ),
        pytest.param(NETWORK + "extra: true\n", id="top-level-key-netplan-rejects"),
        pytest.param(
            NETWORK.replace(
                "          - 1.1.1.1\n",
                '          - 1.1.1.1\n        search: ["x\\nAddress=8.8.8.8/24\\n[Route]"]\n',
            ),
            id="escaped-newline-in-a-value",
        ),
    ],
)
def test_routes_and_dhcp_beyond_the_default_route_are_refused(pc, config):
    assert not pc.validate_network_config(config)[0]


def test_settings_that_move_no_address_or_route_are_kept(pc):
    config = NETWORK.replace(
        "          - 1.1.1.1\n", "          - 1.1.1.1\n        search: [internal]\n"
    ).replace("      routes:\n", "      mtu: 9000\n      routes:\n")
    assert pc.validate_network_config(config)[0], pc.validate_network_config(config)[1]
