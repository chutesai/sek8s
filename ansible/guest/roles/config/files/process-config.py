#!/usr/bin/env python3
"""
validate-config.py - Secure config volume validator for TEE TDX VMs
Validates config files from mounted config volume and sets up system configuration
"""

import base64
import grp
import json
import os
import re
import shutil
import stat
import sys
import yaml
from datetime import datetime
from pathlib import Path

# Configuration Constants
CONFIG_MOUNT_DIR = "/var/config"
BACKUP_DIR = "/var/lib/config-backups"
LOG_FILE = "/var/log/config-validator.log"

# Expected config files in the volume
EXPECTED_FILES = {
    "hostname": "/var/config/hostname",
    "miner-ss58": "/var/config/miner-ss58", 
    "miner-seed": "/var/config/miner-seed",
    "miner-private-key": "/var/config/miner-private-key",
    "network-config.yaml": "/var/config/network-config.yaml"
}

# Target paths for configuration
HOSTNAME_TARGET = "/etc/hostname"
# Miner key files: the config volume carries exactly one. Each maps to the env var the services
# read and its hex length. The private key (current hotkey files) is the 64-byte sr25519 key.
MINER_KEYS = {
    "miner-private-key": ("MINER_PRIVATE_KEY", 128),
    "miner-seed": ("MINER_SEED", 64),
}
# Separate env file for system-manager miner vars only (cache pre-download signing).
# systemd loads this in addition to /etc/system-manager/system-manager.env (build-time);
# we never modify system-manager.env.
SYSTEM_MANAGER_MINER_ENV = "/etc/system-manager/miner.env"
# The validated credentials for the cluster-init steps that create the miner-credentials secret.
# /run/chutes is root-only tmpfs; k3s-post-start stages this file to each step that needs it.
MINER_CREDENTIALS_JSON = "/run/chutes/miner-credentials.json"
# JSON field for each key file, named as in the miner-credentials secret.
MINER_CREDENTIALS_FIELDS = {"miner-private-key": "privateKey", "miner-seed": "seed"}
NETWORK_CONFIG_TARGET = "/etc/netplan/50-config-volume.yaml"

# Optional Docker Hub credentials (config volume); guest applies to cosign + k3s registries
DOCKER_HUB_USER_FILE = os.path.join(CONFIG_MOUNT_DIR, "docker-hub-username")
DOCKER_HUB_TOKEN_FILE = os.path.join(CONFIG_MOUNT_DIR, "docker-hub-token")
DOCKER_CONFIG_DIR = "/etc/admission-controller/docker-config"
DOCKER_CONFIG_JSON = os.path.join(DOCKER_CONFIG_DIR, "config.json")
# The image's k3s registry config (RTMR3-measured, never written at boot) and the copy k3s
# reads (k3s-pre-start sets private-registry), which adds the Docker Hub credentials.
REGISTRIES_TEMPLATE = "/etc/rancher/k3s/registries.yaml"
K3S_REGISTRIES_YAML = "/run/rancher/k3s/registries.yaml"
DOCKER_HUB_AUTH_KEY = "https://index.docker.io/v1/"
# k3s/containerd may match any of these hosts for Hub API traffic.
HUB_REGISTRY_CONFIG_KEYS = (
    "docker.io",
    "registry-1.docker.io",
    "index.docker.io",
)
# Docker Hub IDs are short in practice (~30); cap avoids huge untrusted blobs.
MAX_DOCKER_HUB_USERNAME_LEN = 64
# PATs are short (often ~36 chars); 128 leaves slack for format changes and password login.
MAX_DOCKER_HUB_TOKEN_LEN = 128

def log(message, level="INFO"):
    """Log a message with timestamp"""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    log_entry = f"[{timestamp}] {level}: {message}"
    print(log_entry)
    
    # Ensure log directory exists
    os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
    
    # Write to log file
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(log_entry + "\n")

def validate_ss58_address(address):
    """Validate SS58 address format for Bittensor network.

    This validation is intentionally duplicated in the initramfs shell script
    ansible/guest/roles/prepare-boot-image/files/initramfs/write-validator-auth which runs
    before Python is available.  If you change any of the three criteria below,
    update the shell script to match.

    Criteria (all three must hold):
      1. Length: 40–50 characters
      2. Charset: every character in the base58 alphabet
         (123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz)
      3. Prefix: starts with '5'  (Bittensor mainnet, network prefix 42)
    """
    if not isinstance(address, str):
        return False, "SS58 address must be a string"

    address = address.strip()

    # Criterion 1: length
    if len(address) < 40 or len(address) > 50:
        return False, f"SS58 address length invalid: {len(address)} (expected 40-50 chars)"

    # Criterion 2: base58 charset
    _SS58_CHARS = frozenset("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")
    invalid = [c for c in address if c not in _SS58_CHARS]
    if invalid:
        return False, f"SS58 address contains invalid characters: {invalid}"

    # Criterion 3: Bittensor mainnet prefix
    if not address.startswith('5'):
        return False, "SS58 address should start with '5' for Bittensor mainnet"

    return True, "SS58 address is valid"

def validate_key_content(key, hex_len, label):
    """Validate a miner key: exactly hex_len hex characters, no 0x prefix"""
    if not isinstance(key, str):
        return False, f"{label} must be a string"

    key = key.strip()

    if key.startswith('0x') or key.startswith('0X'):
        return False, f"{label} should not have '0x' prefix"

    if len(key) != hex_len:
        return False, f"{label} length invalid: {len(key)} (expected {hex_len} hex characters)"

    if not re.match(r'^[a-fA-F0-9]+$', key):
        return False, f"{label} contains invalid hex characters"

    return True, f"{label} is valid"

def validate_hostname(hostname):
    """Validate hostname follows RFC standards and security requirements"""
    if not isinstance(hostname, str):
        return False, "Hostname must be a string"
    
    # Remove whitespace
    hostname = hostname.strip()
    
    if len(hostname) > 63:
        return False, "Hostname too long (max 63 characters)"
    
    if not re.match(r'^[a-zA-Z0-9-]+$', hostname):
        return False, "Hostname contains invalid characters"
    
    if hostname.startswith('-') or hostname.endswith('-'):
        return False, "Hostname cannot start or end with hyphen"
    
    return True, "Hostname is valid"

# The address the initramfs range-checked (setup_network); netplan must apply exactly this one.
GUEST_ADDRESS_FILE = "/run/chutes/guest-address"


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that refuses a repeated mapping key, which SafeLoader keeps the last of."""


def _construct_unique_mapping(loader, node, deep=False):
    mapping = loader.construct_mapping(node, deep=deep)
    if len(mapping) != len(node.value):
        raise yaml.constructor.ConstructorError(
            None, None, "repeated mapping key", node.start_mark
        )
    return mapping


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


def _printable(text):
    return all(" " <= ch <= "~" for ch in text)


def _strings(value):
    """Every key and string value in a decoded YAML document."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _default_route(route):
    """A route netplan can only use as the interface's default route."""
    return (
        isinstance(route, dict)
        and set(route) <= {'to', 'via', 'metric', 'on-link'}
        and route.get('to') in ('default', '0.0.0.0/0')
        and 'via' in route
    )


def validate_network_config(network_config):
    """One ethernet interface with one static address, which must be the address the initramfs
    range-checked and recorded: netplan applies the whole file, so nothing in it may bring up
    another."""
    # Printable ASCII and newlines only: the initramfs (awk) and YAML then split lines alike.
    if any(not (" " <= ch <= "~" or ch == "\n") for ch in network_config):
        return False, "Network config may contain only printable ASCII and newlines"
    try:
        # An explicit tag (e.g. `!!null true`) can make PyYAML read a value netplan reads otherwise.
        events = yaml.parse(network_config, Loader=yaml.SafeLoader)
        if any(getattr(e, 'tag', None) for e in events):
            return False, "Network config may not use explicit YAML tags"
        content = yaml.load(network_config, Loader=_UniqueKeyLoader)  # nosec B506
    except yaml.YAMLError as e:
        return False, f"Invalid YAML: {e}"

    # Escapes in double-quoted scalars decode to characters the raw-file check never sees, which an
    # older netplan would write into the networkd files unescaped.
    if not all(_printable(text) for text in _strings(content)):
        return False, "Network config values may contain only printable ASCII"
    if not isinstance(content, dict) or set(content) != {'network'}:
        return False, "Network config must hold only a 'network' section"
    if not isinstance(content['network'], dict):
        return False, "Network config must have a 'network' section"
    config: dict = content['network']
    if config.get('version') != 2:
        return False, "Network config must have version: 2"
    other = sorted(set(config) - {'version', 'renderer', 'ethernets'})
    if other:
        return False, f"Network config may configure only ethernets, not {', '.join(other)}"

    ethernets = config.get('ethernets')
    if not isinstance(ethernets, dict) or len(ethernets) != 1:
        return False, "Network config must configure exactly one ethernet interface"
    (interface, settings), = ethernets.items()
    if not isinstance(settings, dict):
        return False, f"Settings for interface {interface} must be a dictionary"
    if 'dhcp4' in settings or 'dhcp6' in settings:
        return False, f"Interface {interface} must use a static address, not DHCP"
    if 'routing-policy' in settings:
        return False, f"Interface {interface} may not set a routing policy"
    routes = settings.get('routes', [])
    if not isinstance(routes, list) or not all(_default_route(r) for r in routes):
        return False, f"Interface {interface} may set only a default route with a 'via' gateway"
    addresses = settings.get('addresses')
    if not isinstance(addresses, list) or len(addresses) != 1:
        return False, f"Interface {interface} must have exactly one address"
    try:
        with open(GUEST_ADDRESS_FILE) as f:
            checked = f.read().strip()
    except OSError as e:
        return False, f"No address was checked at boot: {e}"
    if not checked:
        return False, "No address was checked at boot: the record is empty"
    if str(addresses[0]) != checked:
        return False, (
            f"Interface {interface} address {addresses[0]} is not the address checked at boot"
        )

    return True, "Network config is valid"


def validate_docker_hub_string(value, max_len, field_label):
    """Parser-safe string check: non-empty after strip, bounded length, no C0 controls (incl. NUL)."""
    if not isinstance(value, str):
        return None, f"{field_label} must be a string"
    stripped = value.strip()
    if not stripped:
        return None, f"{field_label} is empty"
    if len(stripped) > max_len:
        return None, f"{field_label} exceeds max length ({max_len})"
    if any(ord(c) < 32 for c in stripped):
        return None, f"{field_label} contains control characters"
    return stripped, None


def read_docker_hub_credentials():
    """
    Read optional Docker Hub username/token from config volume.
    Returns (username, token) both str if valid, or (None, None) to use anonymous Hub.
    """
    have_user = os.path.isfile(DOCKER_HUB_USER_FILE)
    have_token = os.path.isfile(DOCKER_HUB_TOKEN_FILE)
    if not have_user and not have_token:
        return None, None
    if not have_user or not have_token:
        log("Docker Hub: need both docker-hub-username and docker-hub-token; skipping Hub auth", "WARNING")
        return None, None

    user_raw = read_config_file(DOCKER_HUB_USER_FILE)
    token_raw = read_config_file(DOCKER_HUB_TOKEN_FILE)
    if user_raw is None or token_raw is None:
        log("Docker Hub: failed to read credential files; skipping Hub auth", "WARNING")
        return None, None

    user, u_err = validate_docker_hub_string(user_raw, MAX_DOCKER_HUB_USERNAME_LEN, "docker_hub.username")
    if u_err:
        log(f"Docker Hub username invalid ({u_err}); skipping Hub auth", "WARNING")
        return None, None
    token, t_err = validate_docker_hub_string(token_raw, MAX_DOCKER_HUB_TOKEN_LEN, "docker_hub.token")
    if t_err:
        log(f"Docker Hub token invalid ({t_err}); skipping Hub auth", "WARNING")
        return None, None

    return user, token


def apply_docker_config(username, token):
    """
    Write Docker config.json for cosign (always).
    username and token are both set (str) for authenticated Hub, or both None for anonymous.
    """
    try:
        admission_gid = grp.getgrnam("admission").gr_gid
    except KeyError:
        if username is None and token is None:
            # No admission controller and no Docker Hub creds — nothing to do.
            log("Group 'admission' not found and no Docker Hub credentials present — skipping docker config")
            return True
        log("Group 'admission' not found; cannot configure docker-config", "ERROR")
        return False

    try:
        os.makedirs(DOCKER_CONFIG_DIR, mode=0o750, exist_ok=True)
        os.chmod(DOCKER_CONFIG_DIR, 0o750)
        os.chown(DOCKER_CONFIG_DIR, 0, admission_gid)
    except OSError as e:
        log(f"Failed to prepare {DOCKER_CONFIG_DIR}: {e}", "ERROR")
        return False

    if username is not None and token is not None:
        auth_b64 = base64.b64encode(f"{username}:{token}".encode("utf-8")).decode("ascii")
        docker_cfg = {"auths": {DOCKER_HUB_AUTH_KEY: {"auth": auth_b64}}}
    else:
        docker_cfg = {"auths": {}}

    try:
        with open(DOCKER_CONFIG_JSON, "w", encoding="utf-8") as f:
            f.write(json.dumps(docker_cfg))
        os.chmod(DOCKER_CONFIG_JSON, 0o640)
        os.chown(DOCKER_CONFIG_JSON, 0, admission_gid)
        log(
            f"Wrote {DOCKER_CONFIG_JSON} (hub_auth={'yes' if username else 'no'})",
            "INFO",
        )
    except OSError as e:
        log(f"Failed to write {DOCKER_CONFIG_JSON}: {e}", "ERROR")
        return False

    return True


def write_k3s_registries(username, token):
    """
    Write the registry config k3s reads: the image's template plus Docker Hub auth when given.
    The template itself is not written. The output is root-only on tmpfs.
    """
    try:
        with open(REGISTRIES_TEMPLATE, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        log(f"Cannot read {REGISTRIES_TEMPLATE}: {e}", "ERROR")
        return False
    if not isinstance(data, dict) or not isinstance(data.get("configs", {}), dict):
        log(f"{REGISTRIES_TEMPLATE} is not a registries mapping", "ERROR")
        return False

    configs = data.setdefault("configs", {})
    for key in HUB_REGISTRY_CONFIG_KEYS:
        configs.pop(key, None)
    if username is not None and token is not None:
        for key in HUB_REGISTRY_CONFIG_KEYS:
            configs[key] = {"auth": {"username": username, "password": token}}

    out = yaml.safe_dump(data, default_flow_style=False, sort_keys=False, allow_unicode=True)
    try:
        os.makedirs(os.path.dirname(K3S_REGISTRIES_YAML), mode=0o700, exist_ok=True)
        tmp = K3S_REGISTRIES_YAML + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(out)
        os.replace(tmp, K3S_REGISTRIES_YAML)
    except OSError as e:
        log(f"Failed to write {K3S_REGISTRIES_YAML}: {e}", "ERROR")
        return False
    log(f"Wrote {K3S_REGISTRIES_YAML} (hub_auth={'yes' if username else 'no'})", "INFO")
    return True


def create_backup_dir():
    """Create backup directory"""
    try:
        os.makedirs(BACKUP_DIR, exist_ok=True)
        return True
    except Exception as e:
        log(f"Failed to create backup directory: {e}", "ERROR")
        return False

def read_config_file(filepath):
    """Read and return contents of a config file; only a regular file is read, never a link.

    O_NONBLOCK so a FIFO on the volume cannot stall the boot; it has no effect on regular files.
    """
    try:
        fd = os.open(filepath, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'r', encoding='utf-8') as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                log(f"{filepath} is not a regular file", "ERROR")
                return None
            return f.read().strip()
    except Exception as e:
        log(f"Failed to read {filepath}: {e}", "ERROR")
        return None

def write_target_file(content, target_path, mode=0o644, owner_uid=0, owner_gid=0):
    """Write content to target file with specified permissions"""
    try:
        # Ensure target directory exists
        target_dir = os.path.dirname(target_path)
        os.makedirs(target_dir, exist_ok=True)
        
        # Write new content
        with open(target_path, 'w', encoding='utf-8') as f:
            f.write(content)
        
        # Set permissions and ownership
        os.chmod(target_path, mode)
        os.chown(target_path, owner_uid, owner_gid)
        
        log(f"Successfully wrote {target_path}")
        return True
    except Exception as e:
        log(f"Failed to write {target_path}: {e}", "ERROR")
        return False

def clear_netplan_directory():
    """Clear netplan directory and ensure clean state"""
    try:
        netplan_dir = "/etc/netplan"
        
        # Remove all files in netplan directory
        if os.path.exists(netplan_dir):
            for filename in os.listdir(netplan_dir):
                file_path = os.path.join(netplan_dir, filename)
                if os.path.isfile(file_path):
                    os.remove(file_path)
                    log(f"Removed old netplan file: {filename}")
        else:
            # Create directory if it doesn't exist
            os.makedirs(netplan_dir, exist_ok=True)
        
        log("Netplan directory cleared")
        return True
    except Exception as e:
        log(f"Failed to clear netplan directory: {e}", "ERROR")
        return False

def read_miner_credentials():
    """Read and validate the miner credentials on the config volume.

    Returns (ss58, key_name, key), or None when they are missing or invalid. The volume must carry
    miner-ss58 and exactly one key. (Benchmark launches boot a separate image with its own
    process-config that takes no miner credentials.)
    """
    present = [name for name in ("miner-ss58", *MINER_KEYS) if os.path.isfile(EXPECTED_FILES[name])]
    keys = [name for name in MINER_KEYS if name in present]
    if "miner-ss58" not in present or len(keys) != 1:
        log(
            "Miner credentials need miner-ss58 and exactly one of miner-private-key or "
            f"miner-seed; found {present}",
            "ERROR",
        )
        return None

    ss58 = read_config_file(EXPECTED_FILES["miner-ss58"])
    if ss58 is None:
        return None
    is_valid, msg = validate_ss58_address(ss58)
    if not is_valid:
        log(f"Invalid miner SS58: {msg}", "ERROR")
        return None
    log("Miner SS58 validation passed")

    key_name = keys[0]
    key = read_config_file(EXPECTED_FILES[key_name])
    if key is None:
        return None
    is_valid, msg = validate_key_content(key, MINER_KEYS[key_name][1], key_name)
    if not is_valid:
        log(f"Invalid {key_name}: {msg}", "ERROR")
        return None
    log(f"{key_name} validation passed")
    return ss58, key_name, key

def write_miner_credentials_json(ss58, key_name, key):
    """Write the ss58 and the one key, as validated, to MINER_CREDENTIALS_JSON (root, 0600)."""
    content = json.dumps({"ss58": ss58, MINER_CREDENTIALS_FIELDS[key_name]: key})
    try:
        tmp = MINER_CREDENTIALS_JSON + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content + "\n")
        os.replace(tmp, MINER_CREDENTIALS_JSON)
    except OSError as e:
        log(f"Failed to write {MINER_CREDENTIALS_JSON}: {e}", "ERROR")
        return False
    log(f"Wrote {MINER_CREDENTIALS_JSON}")
    return True

def apply_miner_credentials(ss58, key_name, key):
    """Write the ss58 and the one key to system-manager's miner.env and MINER_CREDENTIALS_JSON."""
    SYSTEM_MANAGER_GID = 10150
    miner_env_content = f"MINER_SS58={ss58}\n{MINER_KEYS[key_name][0]}={key}\n"
    if not write_target_file(miner_env_content, SYSTEM_MANAGER_MINER_ENV, 0o640, owner_uid=0, owner_gid=SYSTEM_MANAGER_GID):
        return False
    return write_miner_credentials_json(ss58, key_name, key)

def validate_and_apply_config():
    """Main validation and configuration function"""
    log("Starting config volume validation")
    
    # Check if config mount directory exists and is mounted
    if not os.path.ismount(CONFIG_MOUNT_DIR):
        log(f"Config volume not mounted at {CONFIG_MOUNT_DIR}", "ERROR")
        return False
    
    # Clear netplan directory first
    if not clear_netplan_directory():
        return False
    
    # Check required files exist (miner credentials are checked in read_miner_credentials).
    required_files = ["hostname", "network-config.yaml"]
    missing_files = [EXPECTED_FILES[k] for k in required_files if not os.path.isfile(EXPECTED_FILES[k])]
    if missing_files:
        log(f"Missing required config files: {missing_files}", "ERROR")
        return False

    # Validate hostname
    hostname_content = read_config_file(EXPECTED_FILES["hostname"])
    if hostname_content is None:
        return False
    
    is_valid, msg = validate_hostname(hostname_content)
    if not is_valid:
        log(f"Invalid hostname: {msg}", "ERROR")
        return False
    log(f"Hostname validation passed: {hostname_content}")

    miner_creds = read_miner_credentials()
    if miner_creds is None:
        return False
    
    # Validate network config
    network_content = read_config_file(EXPECTED_FILES["network-config.yaml"])
    if network_content is None:
        return False
    
    is_valid, msg = validate_network_config(network_content)
    if not is_valid:
        log(f"Invalid network config: {msg}", "ERROR")
        return False
    log("Network config validation passed")
    
    # All validations passed - apply configuration
    log("All validations passed, applying configuration...")

    # Apply hostname
    if not write_target_file(hostname_content + "\n", HOSTNAME_TARGET, 0o644):
        return False

    # Apply miner credentials and system-manager env
    if not apply_miner_credentials(*miner_creds):
        return False

    # Apply network config
    if not write_target_file(network_content, NETWORK_CONFIG_TARGET, 0o600):
        return False

    # Docker Hub (optional): always refresh config.json and the registry config k3s reads
    hub_user, hub_token = read_docker_hub_credentials()
    if not apply_docker_config(hub_user, hub_token):
        return False
    if not write_k3s_registries(hub_user, hub_token):
        return False
    
    # Set hostname immediately
    try:
        with open('/proc/sys/kernel/hostname', 'w') as f:
            f.write(hostname_content)
        log("Hostname applied immediately")
    except Exception as e:
        log(f"Warning: Could not set hostname immediately: {e}", "WARNING")
    
    log("Configuration applied successfully")
    return True

def main():
    """Main entry point"""
    try:
        # Ensure we're running as root for security operations
        if os.geteuid() != 0:
            log("This script must be run as root", "ERROR")
            sys.exit(1)
        
        # Validate and apply configuration
        if validate_and_apply_config():
            log("Config validation and application completed successfully")
            sys.exit(0)
        else:
            log("Config validation failed", "ERROR")
            sys.exit(1)
            
    except KeyboardInterrupt:
        log("Validation interrupted by user", "ERROR")
        sys.exit(1)
    except Exception as e:
        log(f"Unexpected error: {e}", "ERROR")
        sys.exit(1)

if __name__ == "__main__":
    main()