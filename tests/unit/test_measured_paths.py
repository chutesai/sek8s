"""Guard: security-critical privileged boot scripts and policy files must stay in
the RTMR3 measured-path list, so they cannot be swapped/added on the root image
without changing the measurement. Catches accidental removal of a measured path.
"""

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
MINER_CONF = REPO / "ansible/guest/roles/rootfs-measure/files/tee-measure-miner.conf"


def _measured_paths(conf: Path):
    return {
        ln.strip()
        for ln in conf.read_text().splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    }


def test_privileged_boot_paths_are_measured():
    measured = _measured_paths(MINER_CONF)
    required = {
        # Mints the per-VM admission CA each boot and injects its caBundle into the
        # webhook manifests — the admission webhook TLS trust anchor.
        "/usr/local/bin/generate-admission-cert",
        # Debug flag that flips prod fail-poweroff to warn-only; absent on prod, so
        # measuring it makes injecting it on a prod image RTMR3-detectable.
        "/etc/default/generate-admission-cert",
        # Path-restricted root `rm` wrapper the system-manager sudoers grant targets.
        "/usr/local/bin/cache-rm",
        # Runtime integrity verifier and the storage sync that feeds it.
        "/usr/local/bin/rootfs-verify",
        "/usr/local/bin/setup-storage-bind-mounts.sh",
        # Measured helm chart specs (versions/values/flags) and OPA policies.
        "/etc/chutes/charts",
        "/etc/opa/policies",
        # Log shipper config: the validator URL logs egress to, the CRI endpoint pod
        # metadata comes from, and the names deciding which pods are captured at all.
        "/etc/chute-log-shipper",
        # The shared libraries every confined service mmap-execs, plus the kernel
        # modules on disk. Measuring /usr/bin without this covers execve targets
        # only, which is half the executable surface.
        "/usr/lib",
        "/usr/libexec",
        # Group membership and the dynamic loader and interpreter configuration that
        # every root service reads at start.
        "/etc/group",
        "/etc/gshadow",
        "/etc/ld.so.cache",
        "/etc/ld.so.conf",
        "/etc/ld.so.conf.d",
        "/etc/ld.so.preload",
        "/etc/python3",
        "/etc/python3.12",
        "/etc/udev/rules.d",
        "/etc/tmpfiles.d",
        # The k3s registry config as the image ships it: mirrors and the registry.chutes.ai
        # client certificate.
        "/etc/rancher/k3s/registries.yaml",
    }
    missing = required - measured
    assert (
        not missing
    ), f"security-critical paths missing from RTMR3 measured list: {sorted(missing)}"


UNIT_DIRS = REPO / "ansible/guest/roles"

# Environment files under /etc that a unit reads but that are written per VM at boot.
PER_VM_ENVIRONMENT_FILES = {
    # config-manager writes the miner's SS58 and key from the config volume.
    "/etc/system-manager/miner.env",
    # system-status.service ships in the role but is not installed.
    "/etc/system-status/system-status.env",
}


def _environment_files():
    """The /etc paths named by EnvironmentFile= in the guest's units and drop-ins, with the
    gpu-verify template variable resolved from its role defaults."""
    defaults = (UNIT_DIRS / "gpu-verify/defaults/main.yml").read_text()
    gpu_verify_env = next(
        ln.split(":", 1)[1].strip()
        for ln in defaults.splitlines()
        if ln.startswith("gpu_verify_env_file_path:")
    )
    paths = set()
    for unit in UNIT_DIRS.rglob("*"):
        if unit.suffix not in {".service", ".conf", ".j2"} or not unit.is_file():
            continue
        for ln in unit.read_text(errors="ignore").splitlines():
            if not ln.startswith("EnvironmentFile="):
                continue
            path = ln.split("=", 1)[1].lstrip("-").strip()
            path = path.replace("{{ gpu_verify_env_file_path }}", gpu_verify_env)
            if path.startswith("/etc/"):
                paths.add(path)
    return paths


def test_every_environment_file_a_unit_reads_from_etc_is_measured():
    measured = _measured_paths(MINER_CONF)
    found = _environment_files()

    def covered(path):
        return any(path == m or path.startswith(m.rstrip("/") + "/") for m in measured)

    assert "/etc/admission-controller/admission.env" in found
    unmeasured = {p for p in found - PER_VM_ENVIRONMENT_FILES if not covered(p)}
    assert (
        not unmeasured
    ), f"unit environment files missing from RTMR3: {sorted(unmeasured)}"
