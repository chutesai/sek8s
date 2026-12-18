"""Launch configuration — a nested pydantic-settings model.

`LaunchConfig` is the one source of truth for the VM launch config: per-area sections (vm,
miner, network, volumes, devices, runtime, docker_hub, rc) that mirror the `config.yaml` miners
edit — so the existing file loads natively, with no migration. Values resolve
**CLI > env (`CHUTES_CVM_*`, nested with `__`) > config.yaml > defaults** (pydantic-settings
source ordering; nested sections deep-merge across sources). The same model validates a config and
generates a starter one:

  chutes-cvm config init            # write a starter config.yaml generated from this model
  chutes-cvm config verify <file>   # validate a config.yaml against this model
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import sys
from typing import Any, Literal

import yaml
from chutes_cvm.guest.hotkey import PRIVATE_KEY_HEX_LEN, SEED_HEX_LEN, check_key_hex
from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic_settings.sources import YamlConfigSettingsSource


class ConfigError(Exception):
    """A launch config could not be read/validated (message is user-facing)."""


# YAML path the source reads, set by LaunchConfig.from_file before construction. The CLI is
# single-threaded, so a module global is sufficient (and avoids threading it through pydantic).
_yaml_path: "str | None" = None


class VmSection(BaseModel):
    hostname: str = Field(
        default="",
        description="VM hostname (must be unique per miner hotkey)",
        json_schema_extra={"cli": "--hostname"},
    )
    base_image: str = Field(
        default="",
        description="Published image-set dir; empty = /var/lib/chutes/base-images/tdx-guest/",
        json_schema_extra={"cli": "--base-image"},
    )
    vm_image_directory: str = Field(
        default="",
        description="Per-VM image dir; empty = /var/lib/chutes/vm-images/",
        json_schema_extra={"cli": "--vm-image-dir"},
    )


class MinerSection(BaseModel):
    ss58: str = Field(
        default="",
        description="Miner SS58 credential (required unless --benchmark)",
        json_schema_extra={"cli": "--miner-ss58"},
    )
    private_key: str = Field(
        default="",
        description="Miner hotkey privateKey, 128 hex chars without 0x (set this or seed)",
        json_schema_extra={"cli": "--miner-private-key"},
    )
    seed: str = Field(
        default="",
        description="Miner hotkey secretSeed, 64 hex chars without 0x (set this or private_key)",
        json_schema_extra={"cli": "--miner-seed"},
    )

    @field_validator("private_key")
    @classmethod
    def _private_key_format(cls, v: str) -> str:
        return check_key_hex(v, PRIVATE_KEY_HEX_LEN, "miner.private_key") if v else v

    @field_validator("seed")
    @classmethod
    def _seed_format(cls, v: str) -> str:
        return check_key_hex(v, SEED_HEX_LEN, "miner.seed") if v else v

    @model_validator(mode="after")
    def _one_credential(self) -> "MinerSection":
        # The VM refuses a config volume carrying both, so refuse before launching.
        if self.private_key and self.seed:
            raise ValueError("set miner.private_key or miner.seed, not both")
        return self


# The guest's pod and service CIDRs, fixed in the image (cluster_cidr / service_cidr in
# ansible/guest/playbooks/group_vars/all.yml). The VM's network may not overlap them.
GUEST_CLUSTER_NETWORKS = tuple(
    ipaddress.ip_network(n) for n in ("10.42.0.0/16", "10.43.0.0/16")
)

# Address space chute egress may not reach (the chute-attestation-access NetworkPolicy in the
# chutes-miner-gpu chart). The VM's network must lie inside it so chutes cannot reach the node.
CHUTE_EGRESS_BLOCKED_NETWORKS = tuple(
    ipaddress.IPv4Network(n)
    for n in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",
        "100.64.0.0/10",
    )
)


class NetworkSection(BaseModel):
    vm_ip: str = Field(
        default="192.168.100.2",
        description="VM IP address",
        json_schema_extra={"cli": "--vm-ip"},
    )
    bridge_ip: str = Field(
        default="192.168.100.1/24",
        description="Bridge IP with CIDR",
        json_schema_extra={"cli": "--bridge-ip"},
    )
    dns: str = Field(
        default="8.8.8.8",
        description="VM DNS server",
        json_schema_extra={"cli": "--vm-dns"},
    )
    public_interface: str = Field(
        default="",
        description="Public interface; empty = auto-detect from the default route",
        json_schema_extra={"cli": "--public-iface"},
    )
    type: Literal["tap", "user"] = Field(
        default="tap",
        description="Network type: tap (bridged) or user (SLIRP/port forwarding)",
        json_schema_extra={"cli": "--network-type"},
    )
    ssh_port: int = Field(
        default=2222,
        description="SSH port for user-mode networking",
        json_schema_extra={"cli": "--ssh-port"},
    )

    @field_validator("vm_ip")
    @classmethod
    def _vm_ip_format(cls, v: str) -> str:
        try:
            ipaddress.IPv4Address(v)
        except ValueError:
            raise ValueError(f"network.vm_ip must be an IPv4 address, got {v!r}")
        return v

    @field_validator("bridge_ip")
    @classmethod
    def _bridge_ip_format(cls, v: str) -> str:
        try:
            if "/" not in v:
                raise ValueError
            ipaddress.IPv4Interface(v)
        except ValueError:
            raise ValueError(
                f"network.bridge_ip must be an IPv4 address with a prefix (e.g. "
                f"192.168.100.1/24), got {v!r}"
            )
        return v

    @model_validator(mode="after")
    def _addresses_fit_the_guest(self) -> "NetworkSection":
        vm = ipaddress.IPv4Address(self.vm_ip)
        bridge = ipaddress.IPv4Interface(self.bridge_ip)
        for name, net in (
            ("network.vm_ip", ipaddress.IPv4Network(vm)),
            ("network.bridge_ip", bridge.network),
        ):
            for cluster in GUEST_CLUSTER_NETWORKS:
                if net.overlaps(cluster):
                    raise ValueError(
                        f"{name} ({net}) overlaps the guest's cluster range {cluster}"
                    )
            if not any(net.subnet_of(b) for b in CHUTE_EGRESS_BLOCKED_NETWORKS):
                blocked = ", ".join(str(b) for b in CHUTE_EGRESS_BLOCKED_NETWORKS)
                raise ValueError(
                    f"{name} ({net}) must be inside a private range ({blocked}); chute "
                    "egress is blocked only there"
                )
        if self.type == "tap":
            if vm not in bridge.network:
                raise ValueError(
                    f"network.vm_ip {vm} is not in the bridge network {bridge.network}"
                )
            if vm == bridge.ip:
                raise ValueError("network.vm_ip must differ from the bridge address")
        return self


class VolumeSpec(BaseModel):
    size: str = Field(default="", description="Volume size (K/M/G/T)")
    path: str = Field(
        default="", description="Volume path; empty = auto-generate from hostname"
    )


class ConfigVolumeSpec(BaseModel):
    path: str = Field(
        default="", description="Config volume path; empty = config-<hostname>.qcow2"
    )


class VolumesSection(BaseModel):
    """The flags live here rather than on the fields because ``VolumeSpec`` is shared: the same
    ``size``/``path`` pair is the cache's or the storage's depending on which parent holds it, so
    the flag is a function of (parent, field) and only the parent knows both."""

    cache: VolumeSpec = Field(
        default=VolumeSpec(size="5000G"),
        description="Cache volume",
        json_schema_extra={"cli": {"size": "--cache-size", "path": "--cache-volume"}},
    )
    storage: VolumeSpec = Field(
        default=VolumeSpec(size="500G"),
        description="Storage volume",
        json_schema_extra={
            "cli": {"size": "--storage-size", "path": "--storage-volume"}
        },
    )
    config: ConfigVolumeSpec = Field(
        default=ConfigVolumeSpec(),
        description="Config volume",
        json_schema_extra={"cli": {"path": "--config-volume"}},
    )


class DevicesSection(BaseModel):
    #: No ``cli`` entry: the flag that reaches this is ``--skip-bind``, which sets it FALSE.
    #: A flag naming the negation of its field is not "this field's flag", so the launcher
    #: handles it explicitly rather than pretending the mapping is direct.
    bind_devices: bool = Field(
        default=True,
        description="Bind GPU/NVSwitch to vfio-pci (set false to skip binding)",
    )


class RuntimeSection(BaseModel):
    foreground: bool = Field(
        default=False,
        description="Run the VM in the foreground instead of daemonizing",
        json_schema_extra={"cli": "--foreground"},
    )


class DockerHubSection(BaseModel):
    username: str = Field(
        json_schema_extra={"cli": "--docker-hub-username"},
        default="",
        description="Docker Hub username (optional; use with token)",
    )
    token: str = Field(
        json_schema_extra={"cli": "--docker-hub-token"},
        default="",
        description="Docker Hub PAT/password (optional; use with username)",
    )


def cli_fields(
    model: "type[BaseModel] | None" = None, _prefix: "tuple[str, ...]" = ()
) -> "list[tuple[str, tuple[str, ...], Any, str]]":
    """Every config field that has a CLI flag, as ``(flag, path, annotation, help)``.

    The model is the single source of truth for a setting: its YAML key, its env var, its default,
    its description AND its flag. There used to be a second table mapping argparse dests onto
    config paths, which meant every flag was declared twice -- and a flag added to the parser but
    forgotten in the table silently did nothing, which is how ``network.ssh_port`` came to be
    configurable but unplumbed.

    ``json_schema_extra={"cli": "--flag"}`` on a scalar field names its flag. On a field whose type
    is itself a model, ``{"cli": {child: "--flag"}}`` names its children's -- needed because
    ``VolumeSpec`` is shared by cache and storage, so the flag depends on the parent.

    ``help`` is the field's description -- prefixed by the parent's for those parent-named flags,
    since "Volume size" alone does not say which volume.
    """
    model = model or LaunchConfig
    out: "list[tuple[str, tuple[str, ...], Any, str]]" = []
    for name, field in model.model_fields.items():
        ann = field.annotation
        extra = field.json_schema_extra
        cli = extra.get("cli") if isinstance(extra, dict) else None
        if isinstance(ann, type) and issubclass(ann, BaseModel):
            children = cli if isinstance(cli, dict) else {}
            for child, child_field in ann.model_fields.items():
                flag = children.get(child)
                if isinstance(flag, str):
                    help_ = f"{field.description}: {child_field.description}"
                    out.append(
                        (flag, _prefix + (name, child), child_field.annotation, help_)
                    )
            out.extend(cli_fields(ann, _prefix + (name,)))
        elif isinstance(cli, str):
            out.append((cli, _prefix + (name,), ann, field.description or ""))
    return out


class LaunchConfig(BaseSettings):
    """Resolved VM launch configuration (CLI > env > config.yaml > defaults)."""

    model_config = SettingsConfigDict(
        env_prefix="CHUTES_CVM_",
        env_nested_delimiter="__",
        extra="ignore",
        case_sensitive=False,
    )

    vm: VmSection = VmSection()
    miner: MinerSection = MinerSection()
    network: NetworkSection = NetworkSection()
    volumes: VolumesSection = VolumesSection()
    devices: DevicesSection = DevicesSection()
    runtime: RuntimeSection = RuntimeSection()
    docker_hub: DockerHubSection = DockerHubSection()

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls,
        init_settings,
        env_settings,
        dotenv_settings,
        file_secret_settings,
    ):
        # Precedence (first wins): CLI (init kwargs) > env (CHUTES_CVM_*) > config.yaml > defaults.
        sources: list = [init_settings, env_settings]
        if _yaml_path:
            sources.append(YamlConfigSettingsSource(settings_cls, yaml_file=_yaml_path))
        return tuple(sources)

    @classmethod
    def from_file(cls, config_file: "str | None" = None, **overrides) -> "LaunchConfig":
        """Build the resolved config. ``config_file`` is the YAML layer; ``overrides`` is the CLI
        layer (a possibly-nested dict of only the values the user set). Precedence is
        CLI > env > YAML > defaults. Raises ConfigError on read/validation failure."""
        global _yaml_path
        _yaml_path = os.path.abspath(config_file) if config_file else None
        try:
            if _yaml_path:
                if not os.path.exists(_yaml_path):
                    raise ConfigError(f"Config file not found: {_yaml_path}")
                try:
                    with open(_yaml_path) as f:
                        data = yaml.safe_load(f) or {}
                except yaml.YAMLError as e:
                    raise ConfigError(f"Error parsing YAML: {e}") from e
                if not isinstance(data, dict):
                    raise ConfigError("config.yaml must be a mapping at the top level")
                _check_removed_keys(data)
            return cls(**overrides)
        except ValidationError as e:
            raise ConfigError(f"invalid configuration:\n{e}") from e
        finally:
            _yaml_path = None


def _check_removed_keys(data: dict) -> None:
    """Reject config keys the current schema no longer supports, with a clear message."""
    if "advanced" in data:
        raise ConfigError(
            "'advanced' section is no longer supported. Remove it to match the current schema."
        )
    if "enabled" in (data.get("volumes", {}) or {}).get("cache", {}):
        raise ConfigError(
            "'volumes.cache.enabled' has been removed. Delete it from your config."
        )


# ── Template generation (config.yaml from the schema) ────────────────────────────


def _yaml_scalar(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if value == "":
        return '""'
    return f'"{value}"'


def _emit_section(
    instance: Any, model_cls: "type[BaseModel]", indent: int
) -> list[str]:
    """Render a model's fields as commented YAML lines, reading effective values from a default
    ``instance`` (so section-level defaults like cache size=5000G are reflected, not the leaf
    class's own default)."""
    lines: list[str] = []
    pad = "  " * indent
    for name, field in model_cls.model_fields.items():
        ann: Any = field.annotation
        value = getattr(instance, name)
        if isinstance(ann, type) and issubclass(ann, BaseModel):
            lines.append(f"{pad}{name}:")
            lines.extend(_emit_section(value, ann, indent + 1))
        else:
            suffix = f"  # {field.description}" if field.description else ""
            lines.append(f"{pad}{name}: {_yaml_scalar(value)}{suffix}")
    return lines


def render_config_template() -> str:
    """Render a starter config.yaml (nested, with per-field comments) from the model — always in
    sync with LaunchConfig. `chutes-cvm config init` writes this for a miner to edit."""
    header = (
        "# chutes-cvm launch configuration — generated from the schema.\n"
        "# Edit values below, then: chutes-cvm guest launch config.yaml\n"
        "# CLI flags and CHUTES_CVM_* env vars override these at launch.\n"
    )
    # model_construct() gives an instance of pure schema defaults (no env/YAML), so the emitted
    # values reflect the effective defaults (e.g. volumes.cache.size=5000G).
    defaults = LaunchConfig.model_construct()
    return header + "\n".join(_emit_section(defaults, LaunchConfig, 0)) + "\n"


def _cmd_init(args) -> int:
    """`chutes-cvm config init` — write a starter config.yaml (from the schema) to --output."""
    if os.path.exists(args.output) and not args.force:
        print(
            f"chutes-cvm: {args.output} already exists — pass --force to overwrite.",
            file=sys.stderr,
        )
        return 1
    with open(args.output, "w") as f:
        f.write(render_config_template())
    print(
        f"Created {args.output} (generated from the schema). Edit it, then `chutes-cvm guest launch`."
    )
    return 0


def _cmd_verify(args) -> int:
    """`chutes-cvm config verify <file>` — validate a config.yaml against the schema."""
    try:
        LaunchConfig.from_file(args.config_file)
    except ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(f"OK: {args.config_file} is valid")
    return 0


def main(argv=None):
    """`chutes-cvm config <verb>` — manage the launch config.yaml (init / verify)."""
    parser = argparse.ArgumentParser(
        prog="chutes-cvm config", description="Manage the launch config.yaml."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser(
        "init",
        help="generate a starter config.yaml from the schema (for a miner to edit)",
    )
    p_init.add_argument(
        "-o",
        "--output",
        default="config.yaml",
        help="output path (default: ./config.yaml)",
    )
    p_init.add_argument(
        "--force", action="store_true", help="overwrite an existing file"
    )
    p_init.set_defaults(func=_cmd_init)

    p_verify = sub.add_parser(
        "verify", help="validate a config.yaml against the schema"
    )
    p_verify.add_argument("config_file", help="path to the config.yaml to validate")
    p_verify.set_defaults(func=_cmd_verify)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
