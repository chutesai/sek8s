"""Static checks on the guest AppArmor profiles.

These run the real `apparmor_parser` over each profile (skipped where the binary
is absent) and pin the one rule whose absence broke boot: `sek8s.deny-sensitive-default`
auto-attaches to /usr/bin/bash, so every k3s cluster-init step — which the post-start
wrapper invokes as `bash <script>` — runs confined by it. Under `abi <abi/4.0>` D-Bus
method calls are mediated separately from the socket, so without explicit dbus rules
`systemctl is-active k3s` inside a step failed with "Failed to connect to bus:
Permission denied" while the same call in the unconfined wrapper succeeded.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from jinja2 import Template

from . import apparmor_rules as ar

REPO = Path(__file__).resolve().parents[2]
ROLE = REPO / "ansible/guest/roles/apparmor-hardening"
PROFILE_DIR = ROLE / "files/profiles"
ABSTRACTION_DIR = ROLE / "templates/abstractions"
CLEANUP = REPO / "ansible/guest/roles/cleanup-orchestration"


def _installed_profiles() -> list[str]:
    """Profile FILES the apparmor-hardening role actually installs.

    Derived from the role's install loop, not hardcoded: a hardcoded list silently
    stops compile-checking a profile someone adds. sek8s.k3s-init was missing from the
    old constant for exactly that reason. Everything here is repo source -- no guest
    needed.
    """
    tasks = (ROLE / "tasks/main.yml").read_text()
    block = tasks.split("Install sek8s AppArmor profiles", 1)[1]
    block = block.split("loop:", 1)[1]
    names = []
    for line in block.splitlines():
        m = re.match(r"\s*-\s+(sek8s\.[\w.-]+)\s*$", line)
        if not m:
            if names:  # loop ended
                break
            continue
        names.append(m.group(1))
    assert names, "could not parse the profile install loop; re-point this helper"
    return names


def _declared_profile_names(profile_file: str) -> list[str]:
    """Every profile NAME a file declares. One file may declare several: sek8s.k3s-init
    carries one per measured init script, and it is those names -- not the filename --
    that must appear in the boot verifier's loaded-profile check."""
    text = (PROFILE_DIR / profile_file).read_text()
    return re.findall(r"^profile\s+([\w.-]+)", text, re.M)


PROFILES = _installed_profiles()


@pytest.fixture(scope="module")
def include_dir(tmp_path_factory):
    """Render the Jinja abstractions so the parser can resolve the includes."""
    root = tmp_path_factory.mktemp("apparmor")
    out = root / "abstractions"
    out.mkdir()
    for name in ("sek8s-cache-deny", "sek8s-secrets-deny", "sek8s-shell-base"):
        template = Template((ABSTRACTION_DIR / f"{name}.j2").read_text())
        (out / name).write_text(template.render(debug_build=False))
    return root


@pytest.mark.parametrize("profile", PROFILES)
def test_profile_parses(profile, include_dir):
    parser = shutil.which("apparmor_parser")
    if parser is None:
        pytest.skip("apparmor_parser not available")

    result = subprocess.run(
        [parser, "-Q", "-K", "-I", str(include_dir), str(PROFILE_DIR / profile)],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr


def test_verifier_covers_every_installed_profile():
    """The boot verifier powers off on a missing profile — keep its list in sync.

    Compared as SETS of declared profile names, not filenames: sek8s.k3s-init ships one
    profile per measured init script, and it is those names the kernel loads and the
    verifier greps for. Matching on the filename would pass while all three children
    went unverified.

    Both sides are parsed, so a name appearing only in the verifier's comment block no
    longer satisfies it -- the previous whole-file substring check accepted that.
    """
    verifier = (ROLE / "files/verify-apparmor-profiles.sh").read_text()
    listed = set()
    for line in verifier.splitlines():
        line = line.split("#", 1)[0].strip()
        if line.startswith("sek8s."):
            listed.add(line)

    declared = {n for f in PROFILES for n in _declared_profile_names(f)}

    assert declared == listed, (
        f"verifier list is out of sync with the installed profiles.\n"
        f"  installed but unverified: {sorted(declared - listed)}\n"
        f"  verified but not installed: {sorted(listed - declared)}\n"
        f"An unverified profile can fail to load with no boot-time signal; a verified "
        f"profile that is not installed powers the guest off on every boot."
    )


def test_every_staged_cluster_init_script_has_its_own_profile():
    """k3s-post-start stages files only for scripts in its map and runs each under
    sek8s.k3s-init.<script>; a map entry without that profile runs the script without access to
    its staged file, and a profile without a map entry is never used."""
    post_start = (REPO / "ansible/guest/roles/k3s/files/k3s-post-start.sh").read_text()
    block = post_start.split("declare -A INIT_SCRIPT_STAGED_FILES=(", 1)[1]
    block = block.split("\n)", 1)[0]
    staged = {
        f"sek8s.k3s-init.{name.removesuffix('.sh')}"
        for name in re.findall(r'^\s*\["([^"]+)"\]=', block, re.M)
    }
    profiles = set(_declared_profile_names("sek8s.k3s-init"))

    assert "sek8s.k3s-init.03-k3s-miner-credentials" in staged
    assert staged == profiles


def effective_policy(profile_name, include_dir):
    """Profile text plus its rendered sek8s-* includes.

    Rules live in abstractions as often as in the profile — sek8s-shell-base carries the D-Bus
    grants and the capability denies — so asserting against the profile file alone tests the wrong
    thing. What is enforced is the composition.
    """
    text = (PROFILE_DIR / profile_name).read_text()
    for inc in (include_dir / "abstractions").iterdir():
        if f"include <abstractions/{inc.name}>" in text:
            text += "\n" + inc.read_text()
    return text


def test_default_profile_allows_systemd_dbus(include_dir):
    """Confined shells must be able to run `systemctl is-active`.

    The k3s cluster-init steps depend on it; denying it restart-looped the VM.
    """
    policy = effective_policy("sek8s.deny-sensitive-default", include_dir)
    assert "peer=(name=org.freedesktop.systemd1)" in policy
    assert "peer=(name=org.freedesktop.DBus)" in policy
    # The AF_UNIX rule is required alongside the dbus rules under abi <abi/4.0>; without it the
    # connect() fails before any method call is mediated.
    assert "unix (connect, send, receive) type=stream" in policy


@pytest.mark.parametrize("profile", ["sek8s.deny-sensitive-default", "sek8s.k3s-init"])
def test_block_devices_and_mknod_are_denied(profile, include_dir):
    """The path denies cover mounted filesystems only; the block device under each one (and a new
    node made for it with mknod) would read the same contents without those paths."""
    policy = effective_policy(profile, include_dir)
    for device in ("/dev/vd*", "/dev/dm-*", "/dev/mapper/**", "/dev/nvme*", "/dev/sd*"):
        assert f"deny {device} rw," in policy, device
    assert "deny capability mknod," in policy


def test_default_profile_still_denies_the_sensitive_paths(include_dir):
    """The D-Bus grant must not have widened what this profile exists to block."""
    policy = effective_policy("sek8s.deny-sensitive-default", include_dir)
    assert "include <abstractions/sek8s-cache-deny>" in policy
    assert "include <abstractions/sek8s-secrets-deny>" in policy
    for capability in ("sys_module", "mac_admin", "mac_override", "sys_rawio"):
        assert f"deny capability {capability}," in policy
    # sys_boot is denied in the profile itself, not the shared base: measured init scripts need it
    # for their fail-closed poweroff, a stray shell must not have it.
    assert (
        "deny capability sys_boot,"
        in (PROFILE_DIR / "sek8s.deny-sensitive-default").read_text()
    )


def test_setup_cache_walk_needs_no_read_bypass_and_repairs_modes_first():
    """The recursive walk repairs modes before ownership and needs no read-only bypass.

    The tree is owned by uid 1000 with no access for other users, so the walk, which runs as
    uid 0, crosses those directories with `capability dac_override`. The profile grants it and
    bounds it to the cache tree. `.xdg-cache` needs the same capability: it is created inside
    the tree after the recursive chown has handed the root to uid 1000.

    chmod -R still comes first: it gives each directory owner and group access on the
    pre-order visit, and chown -R repairs nothing.

    `dac_read_search` stays out: nothing here needs a separate read bypass.
    """
    profile = (PROFILE_DIR / "sek8s.setup-cache").read_text()
    assert "capability dac_read_search," not in profile
    assert "capability dac_override," in profile

    script = (
        REPO / "ansible/guest/roles/cache-volume/files/setup-cache.sh"
    ).read_text()
    chmod_at = script.index('chmod -R u=rwX,g=rwX,o= "$SNAP_CACHE"')
    chown_at = script.index('chown -R "$SNAP_OWNER" "$SNAP_CACHE"')
    assert chmod_at < chown_at, (
        "chown -R now runs before chmod -R; an unreadable directory will abort the script "
        "and OnFailure=poweroff.target bricks the VM"
    )


def test_setup_cache_repairs_modes_before_changing_ownership():
    """chmod -R must precede chown -R on the cache tree.

    chmod repairs each directory's mode on the pre-order visit so the walk can descend; chown
    repairs nothing, so running it first aborts on any directory the unit cannot read. The
    capability grant above also covers this, but the ordering must not silently regress.
    """
    script = (
        REPO / "ansible/guest/roles/cache-volume/files/setup-cache.sh"
    ).read_text()
    chmod_at = script.index('chmod -R u=rwX,g=rwX,o= "$SNAP_CACHE"')
    chown_at = script.index('chown -R "$SNAP_OWNER" "$SNAP_CACHE"')
    assert (
        chmod_at < chown_at
    ), "chown -R runs before chmod -R; an unreadable dir will brick boot"


def test_verifier_is_anchored_by_a_measured_drop_in():
    """The AppArmor verifier must be a hard dependency of what it guards, on enforcing builds.

    `Requires=` is what makes a non-enforcing profile fail closed rather than advisory, and it
    also reaches the verifier through a MEASURED drop-in rather than only its unmeasured
    multi-user.target.wants symlink.

    The anchors live in their own `apparmor-verify.conf` drop-ins rather than the shared
    runtime-dependencies.conf, because `Requires=` starts a unit regardless of whether it is
    enabled — so on a debug build, where the profiles load in complain mode and the verifier
    would power the VM off, the file has to be absent rather than merely disabled. Hence the
    install task is gated and paired with an explicit removal.
    """
    for unit in ("k3s", "system-manager"):
        conf = (CLEANUP / f"files/{unit}.service.d/apparmor-verify.conf").read_text()
        assert (
            "Requires=verify-apparmor-profiles.service" in conf
        ), f"{unit}: lost the hard dependency on the AppArmor verifier"
        assert "After=verify-apparmor-profiles.service" in conf

    tasks = (CLEANUP / "tasks").rglob("*.yml")
    gated = [t for t in tasks if "apparmor-verify.conf" in t.read_text()]
    assert gated, "no task installs the apparmor-verify drop-ins"
    for t in gated:
        text = t.read_text()
        assert (
            "debug_build" in text
        ), f"{t.name}: drop-in install is not gated on debug_build"
        assert "state: absent" in text, (
            f"{t.name}: no removal task — a rebuilt debug image would inherit a stale "
            f"enforcing drop-in and power itself off"
        )


def test_measured_paths_cover_the_drop_in_directories():
    """/etc/systemd/system must stay measured, or the anchoring above is inert."""
    conf = (
        REPO / "ansible/guest/roles/rootfs-measure/files/tee-measure-miner.conf"
    ).read_text()
    entries = {
        line.split("#", 1)[0].strip()
        for line in conf.splitlines()
        if line.split("#", 1)[0].strip()
    }
    assert "/etc/systemd/system" in entries


def test_run_chutes_perms_units_do_not_run_through_a_confined_bin():
    """A unit fixing up permissions under /run/chutes must exec its tools directly.

    sek8s.deny-sensitive-default auto-attaches to @{confined_bins} and denies
    `/run/chutes/ r`, so wrapping in `/bin/sh -c` pulls the unit into a profile written
    for a stray or escaped shell -- not for a measured oneshot with a fixed ExecStart.
    Under it any recursive walk fails, because enumerating a directory needs a read,
    and whether that bites depends on whether the unit beat apparmor.service to it.
    Exec'ing chgrp/chmod directly sidesteps the question: they are not in the
    attachment list, so the unit behaves the same either way.

    This fails if a shell wrapper appears OR if one of these tools is ever added to
    @{confined_bins}, which is the drift that would silently reintroduce the race.
    """
    profile = (PROFILE_DIR / "sek8s.deny-sensitive-default").read_text()
    declaration = next(
        line for line in profile.splitlines() if line.startswith("@{confined_bins} =")
    )
    confined = set()
    for token in declaration.split("=", 1)[1].split():
        if "{" in token:
            stem, names = token.split("{", 1)
            confined.update(stem + name for name in names.rstrip("}").split(","))
        else:
            confined.add(token)
    assert "/bin/sh" in confined, "confined_bins parse failed"

    units = [
        p
        for p in (REPO / "ansible/guest/roles").rglob("*.service")
        if any(
            line.startswith("ExecStart") and "/run/chutes" in line
            for line in p.read_text().splitlines()
        )
    ]
    assert {p.name for p in units} == {
        "registry-tls-config.service"
    }, "a new /run/chutes perms unit appeared; confirm it execs its tools directly"

    for unit in units:
        for line in unit.read_text().splitlines():
            if not line.startswith("ExecStart"):
                continue
            binary = line.split("=", 1)[1].split()[0].lstrip("-@:+!")
            assert (
                binary not in confined
            ), f"{unit.name}: {binary} is in @{{confined_bins}}; reads under /run/chutes are denied"


def test_signing_keys_need_no_group_or_perms_unit():
    """The fetched signing keys are public, so nothing re-permissions them after boot.

    They are cosign/GPG *public* keys, RSA-verified against the measured root key in
    the initramfs and written 0644 under a 0755 directory there. A `chutes-keys` group
    and a boot-time chgrp unit once existed for them; both gated access to data that
    was already world-readable, so their only effect was an occasionally-failing unit.
    Reintroducing either means reintroducing that -- and a supplementary GID would not
    map into admission-controller's PrivateUsers= namespace anyway.
    """
    role = REPO / "ansible/guest/roles/signing-keys"
    assert not (
        role / "files/signing-keys-config.service"
    ).exists(), "the perms unit is back; the keys are public and need no chgrp"

    for path in role.rglob("*"):
        if path.is_file():
            assert (
                "chutes-keys" not in path.read_text()
            ), f"{path.name} references the removed chutes-keys group"

    drop_in = (role / "files/admission-controller-signing-keys.conf").read_text()
    assert "SupplementaryGroups" not in drop_in
    assert "BindReadOnlyPaths=-/run/chutes/signing-keys" in drop_in


def test_run_chutes_is_created_unreachable_at_every_site():
    """/run/chutes must be created 0700 by every initramfs script that creates it.

    Nothing reaches it by ambient traversal. The three non-root services that need
    something from it -- admission-controller, chute-log-shipper, attestation-service --
    each mount a private tmpfs over /run/chutes in their own namespace and bind in only
    their subtree, so every reach is declared in a unit file rather than granted by the
    directory mode. system-manager needs nothing: its EnvironmentFile is read by PID 1
    as root before the drop to User=.

    The mode used to be decided by whichever script created the directory first, and the
    winner set it only by accident: `mkdir -m 700 -p /run/chutes/vm-root-ca` applies -m to
    the FINAL component only, so the intermediate /run/chutes landed at the umask default
    of 0755 and every later `mkdir -m 700 -p /run/chutes` was a no-op.
    """
    creators = {}
    for script in sorted((REPO / "ansible/guest/roles").glob("*/files/initramfs/*")):
        if not script.is_file():
            continue
        for number, line in enumerate(script.read_text().splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("mkdir") and stripped.endswith("/run/chutes"):
                creators[f"{script.name}:{number}"] = stripped

    assert creators, "no /run/chutes creation sites found; did the scripts move?"
    for where, command in creators.items():
        assert command == "mkdir -m 0700 -p /run/chutes", (
            f"{where}: {command!r} -- every site must set 0700 explicitly so no boot "
            f"ordering can decide the mode"
        )


def _split_shipper_rules():
    """The shipper profile's rule lines, split into (parent-only, child-only).

    Rules only -- comments are dropped, because the parent's comments legitimately name
    the paths the child owns when explaining why they are not granted here.
    """
    text = (PROFILE_DIR / "sek8s.chute-log-shipper").read_text()
    outer, marker, child = text.partition("profile crictl")
    assert marker, "the crictl child profile is gone"

    def rules(block):
        return [
            line.strip()
            for line in block.splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]

    return rules(outer), rules(child)


def test_cri_socket_is_reachable_only_from_the_crictl_child():
    """The containerd socket must live in the child profile, not the shipper's own.

    The CRI socket is full control of containerd -- pull, run and exec any image, with no
    admission or cosign in the path. crictl-pods-helper allowlists two read-only verbs, but
    an `rix` grant makes that decorative: rix inherits the parent profile, so a process that
    can exec /usr/local/bin/k3s directly never passes through the wrapper at all. The
    boundary only exists if the transition is `cx ->` and the socket plus the k3s binary are
    granted solely inside the child.

    That matters here because the shipper's input is attacker-controlled: a chute writes the
    log lines it parses. This is the difference between a parsing bug in the shipper being a
    crash and being cluster-wide code execution.
    """
    outer, child = _split_shipper_rules()

    assert any(
        rule == "/usr/local/bin/crictl-pods-helper cx -> crictl," for rule in outer
    ), "the wrapper must transition to the child, not inherit via rix/px"

    for path in (
        "/run/k3s/containerd/containerd.sock",
        "/usr/local/bin/k3s",
        "/var/lib/rancher/k3s/data/*/bin/k3s",
    ):
        assert not any(
            rule.startswith(f"{path} ") for rule in outer
        ), f"{path} is reachable from the parent profile"
        assert any(
            rule.startswith(f"{path} ") for rule in child
        ), f"{path} is missing from the crictl child"


def test_log_shipper_cannot_exec_a_shell_outside_the_crictl_child():
    """No shell in the parent profile.

    /bin/bash was granted at top level so the wrapper script could run. With the wrapper
    behind `cx ->` the shell belongs in the child; leaving it in the parent hands a shell to
    the long-running process for free, which is the first thing an exploit wants.
    """
    outer, child = _split_shipper_rules()
    for shell in (
        "/bin/bash",
        "/bin/sh",
        "/bin/dash",
        "/usr/bin/bash",
        "/usr/bin/dash",
    ):
        assert not any(
            rule.startswith(f"{shell} ") for rule in outer
        ), f"{shell} is executable from the parent profile; it belongs in the child"
    assert any(rule.startswith("/usr/bin/dash ") for rule in child)
    assert not any(
        rule.startswith(("/bin/bash ", "/usr/bin/bash ")) for rule in child
    ), "bash in the crictl child re-opens the $BASH_ENV path into the socket"


def test_crictl_wrapper_is_not_bash():
    """The wrapper must be POSIX sh, because it is the door into the socket profile.

    bash sources $BASH_ENV before running the script body -- verified by execution -- so
    with a bash wrapper a caller that already had code execution in the parent profile
    could set BASH_ENV and have its payload run inside the crictl child, which holds the
    CRI socket. That defeats the allowlist entirely. dash reads neither $BASH_ENV nor,
    non-interactively, $ENV.
    """
    wrapper = REPO / "ansible/guest/roles/chute-log-shipper/files/crictl-pods-helper"
    first = wrapper.read_text().splitlines()[0]
    assert first == "#!/bin/sh", f"wrapper shebang is {first!r}, not #!/bin/sh"
    assert (
        "pipefail" not in wrapper.read_text()
    ), "set -o pipefail is not POSIX; dash rejects it"


def test_every_run_chutes_consumer_declares_its_own_subtree():
    """With /run/chutes at 0700, reaching into it must be declared, not inherited.

    A bind at the SAME path does not grant reach: resolution still walks the real 0700
    /run/chutes before crossing the mount (verified by execution -- a bind under a parent
    with no search bit is unreadable, and restoring only o+x makes it readable). So each
    consumer mounts a private tmpfs over /run/chutes and binds its subtree into that.
    Dropping the TemporaryFileSystem= while keeping the bind looks harmless and silently
    breaks the service at boot, which is what this pins.

    system-manager is deliberately absent: it references /run/chutes only through
    EnvironmentFile=, which PID 1 reads as root before dropping to User=.
    """
    roles = REPO / "ansible/guest/roles"
    units = {
        path.name: path.read_text()
        for path in list(roles.glob("*/files/*.service"))
        + list(roles.glob("*/files/*.conf"))
    }

    binders = {
        name: [
            line.split("=-", 1)[1].strip()
            for line in text.splitlines()
            if line.startswith("BindReadOnlyPaths=-/run/chutes")
        ]
        for name, text in units.items()
        if "BindReadOnlyPaths=-/run/chutes" in text
    }
    assert binders == {
        "admission-controller-signing-keys.conf": ["/run/chutes/signing-keys"],
        "admission-registry-tls.conf": ["/run/chutes/registry-tls"],
        "attestation-service.service": ["/run/chutes/proxy-tls"],
        "chute-log-shipper.conf": ["/run/chutes/registry-tls"],
    }, "the set of units binding under /run/chutes changed"

    for name in binders:
        # A drop-in may rely on the tmpfs declared in the unit it drops into.
        owner = "admission-controller.service" if name.startswith("admission") else name
        assert "TemporaryFileSystem=/run/chutes:ro,mode=0755" in units[owner], (
            f"{name}: binds under /run/chutes without an explicit-mode TemporaryFileSystem= "
            f"(declared in {owner}); the bind alone cannot cross the 0700 parent"
        )


def test_system_manager_reads_nothing_from_run_chutes():
    """system-manager holds no /run/chutes grant, because it opens nothing there.

    ALLOWED_VALIDATORS arrives via EnvironmentFile=/run/chutes/validator-auth.env, which
    PID 1 reads as root before dropping to User=system-manager. The cosign key paths are
    fields on AdmissionConfig, and nothing under sek8s/system_manager/ references a public
    key or a signature. Both grants were dead; re-adding one would also make this service
    a fourth consumer needing a bind under the 0700 parent.
    """
    profile = (PROFILE_DIR / "sek8s.system-manager").read_text()
    rules = [
        line.strip()
        for line in profile.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    grants = [
        r for r in rules if r.startswith("/run/chutes") and not r.startswith("deny")
    ]
    assert (
        not grants
    ), f"system-manager grants /run/chutes paths it does not read: {grants}"


def test_dac_read_search_comment_matches_what_the_profile_actually_grants():
    """The drop-in's account of CAP_DAC_READ_SEARCH must stay true to the profile.

    This documents a capability, so a wrong description is the whole defect: the comment
    used to say AppArmor bounded the bypass to the pod logs and the shipper's own files.
    It does not — the profile also grants read over /proc, /sys, /usr/lib and /opt/sek8s,
    and CAP_DAC_READ_SEARCH applies to every one of them, so root-only files there are
    readable too. Someone reading the old comment would have sized the grant wrongly.

    Pinning the prose alone would rot in the other direction: narrow the profile and the
    comment becomes pessimistic but the test still passes. So this checks BOTH sides —
    every tree the comment admits to is one the profile really opens.
    """
    conf = (
        REPO / "ansible/guest/roles/chute-log-shipper/files/chute-log-shipper.conf"
    ).read_text()
    profile = (PROFILE_DIR / "sek8s.chute-log-shipper").read_text()

    assert "CAP_DAC_READ_SEARCH" in conf, "the capability moved; re-point this test"
    assert (
        "wider than the pod logs" in conf
    ), "the drop-in no longer admits the bypass reaches past the pod logs"

    rules = [
        line.strip()
        for line in profile.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    for tree in ("/proc", "/sys", "/usr/lib", "/opt/sek8s"):
        named = tree in conf
        granted = any(
            (
                r.startswith(("@{PROC}", "@{sys}"))
                if tree in ("/proc", "/sys")
                else r.startswith(tree)
            )
            for r in rules
        )
        assert named and granted, (
            f"{tree}: comment says {named}, profile grants {granted} — the drop-in's "
            f"description of the DAC bypass no longer matches the profile"
        )


def test_denied_secrets_are_denied_at_every_path_they_are_reachable_by():
    """A deny must cover every path a secret is reachable by, not just its canonical one.

    AppArmor mediates the path used to open a file, and `sek8s-shell-base` grants `/** rwlkm`.
    So for anything the storage volume holds, denying only the canonical path leaves the
    storage path wide open: setup-storage-bind-mounts.sh syncs a tree into /cache/storage/<sub>
    and then bind-mounts it back over the original, giving the same inode two names.

    The k3s cluster join token is the live case — it is the cluster bootstrap credential, and
    `cat /cache/storage/k3s/server/token` reached it while only the /var/lib path was denied.
    This fails if a new storage-backed tree gains a denied path without its alias.
    """
    deny = (ABSTRACTION_DIR / "sek8s-secrets-deny.j2").read_text()
    script = (
        REPO / "ansible/guest/roles/cache-volume/files/setup-storage-bind-mounts.sh"
    ).read_text()

    storage_base = re.search(r'^STORAGE_BASE="([^"]+)"', script, re.M)
    assert storage_base, "STORAGE_BASE moved; re-point this test"
    base = storage_base.group(1)

    # (storage subdir, path it is bind-mounted over) for every synced tree
    mounts = re.findall(r'^\s*"(\S+)\s+(\S+)"', script, re.M)
    assert mounts, "no bind-mount table found; re-point this test"

    denied = re.findall(r"^\s*\{\{ deny_kw \}\}\s+(\S+)\s", deny, re.M)
    for canonical in denied:
        for subdir, mounted_over in mounts:
            if not canonical.startswith(mounted_over.rstrip("/") + "/"):
                continue
            alias = canonical.replace(mounted_over.rstrip("/"), f"{base}/{subdir}", 1)
            assert alias in denied, (
                f"{canonical} is denied but its storage alias {alias} is not — "
                f"{mounted_over} is bind-mounted from {base}/{subdir}, so any confined "
                f"binary reads it by the other name"
            )


def test_log_shipper_profile_never_permits_an_unconfined_exec():
    """With NoNewPrivileges=false, this profile is the only barrier left.

    The service runs `NoNewPrivileges=false` because AppArmor refuses a `cx ->` domain
    transition under no_new_privs, and the crictl child profile depends on that transition.
    That trade is sound only while every exec the profile permits stays inside AppArmor's
    control: a `ux`/`Ux` rule would drop the target out of confinement entirely, and without
    no_new_privs there is nothing underneath to catch a setuid binary reached that way.

    So the two must be decided together. If this assertion ever needs relaxing, the question
    is whether NoNewPrivileges can go back to true, not whether the rule is convenient.
    """
    conf = (
        REPO / "ansible/guest/roles/chute-log-shipper/files/chute-log-shipper.conf"
    ).read_text()
    profile = (PROFILE_DIR / "sek8s.chute-log-shipper").read_text()

    nnp_off = "NoNewPrivileges=false" in conf
    unconfined_exec = re.findall(r"^\s*\S+\s+\w*[uU]x,\s*$", profile, re.M)

    assert not (nnp_off and unconfined_exec), (
        f"NoNewPrivileges is off and the profile permits an unconfined exec: "
        f"{unconfined_exec}. Either keep every exec confined, or restore no_new_privs."
    )


def _exec_targets(profile_text: str) -> set[str]:
    """Every path the profile permits execing, in the parent or any child profile."""
    return {
        m.group(1)
        for m in re.finditer(
            r"^\s*(/\S+)\s+\w*[icpuIPCU]?x(\s*->\s*\w+)?,\s*$", profile_text, re.M
        )
    }


def test_every_sudoers_target_is_usable_by_the_profile():
    """A sudo grant the profile cannot reach is a privileged path that silently fails.

    sudo is setuid-root, so euid is 0 at exec and no capability check is involved — the
    escalation itself works. What does NOT work is the exec of the target, which AppArmor
    mediates as an ordinary path rule against the profile sudo inherited. So a sudoers entry
    with no matching exec rule produces a grant that looks configured and is dead.

    That is invisible in testing: debug builds load these profiles in complain mode, and the
    rarely-taken grant (cache-rm fires only on the EACCES fallback for pod-owned files) is the
    one least likely to be exercised before production.
    """
    tasks = (REPO / "ansible/guest/roles/system-manager/tasks/main.yml").read_text()
    granted = re.findall(
        r"^\s*system-manager ALL=\(ALL\) NOPASSWD:\s*(\S+)", tasks, re.M
    )
    assert granted, "sudoers block moved; re-point this test"

    profile = (PROFILE_DIR / "sek8s.system-manager").read_text()
    execable = _exec_targets(profile)

    missing = [g for g in granted if g not in execable]
    assert not missing, (
        f"sudoers grants {missing} to system-manager but the profile permits no exec of "
        f"them — the grant is dead and fails only when the path is finally taken"
    )

    # Exec'ing the target is necessary but not sufficient: sudo has to get that far. A
    # production guest reported "unable to open /etc/sudo.conf", "unable to change to root
    # gid" and "error initializing audit plugin sudoers_audit" — the reads were missing, and
    # so were the capabilities. sudo is setuid-root so euid is already 0 and the kernel holds
    # these in root's permitted set, but AppArmor mediates capability USE per profile.
    rules = ar.parse(profile)
    for path in ("/etc/sudo.conf", "/etc/sudoers", "/etc/sudoers.d/system-manager"):
        assert ar.grants(rules, path, "r"), f"sudo cannot read its own policy: {path}"
    # Granted, not merely mentioned: `deny capability setuid,` contains the substring
    # `capability setuid,`, so the old check passed on an INVERTED rule.
    granted = ar.capabilities(rules)
    for cap in ("setuid", "setgid", "audit_write"):
        assert cap in granted, (
            f"sudo needs CAP_{cap.upper()}; the kernel grants it to root but AppArmor "
            f"mediates capability use per profile, so the profile must declare it "
            f"(granted here: {sorted(granted)})"
        )

    # Reaching sudoers is still not enough: sudo runs the full PAM stack. pam_unix's ACCOUNT
    # stage execs the setgid-shadow helper rather than reading /etc/shadow itself, and the
    # denied execve surfaces as sudo's misleading "account validation failure, is your account
    # locked?" — an account-state message for a path denial. /etc/pam.d/sudo also carries two
    # `session required pam_env.so` lines, one per file, and `required` means an unreadable
    # file fails the session.
    chkpwd = [
        r
        for r in ar.exec_rules(rules)
        if ar._matches(r.target, "/usr/sbin/unix_chkpwd")
    ]
    assert chkpwd, (
        "pam_unix(sudo:account) execs unix_chkpwd; without an exec rule sudo dies reporting "
        "a locked account. Checked by resolved path, so /{,usr/}{,s}bin/... counts."
    )
    # Px, not ix: inheriting would need /etc/shadow in THIS profile. The stock unix-chkpwd
    # profile carries that read, so the password database stays out of a network-facing
    # service. A drop to ix would silently require widening us instead.
    assert any(
        "P" in r.perms for r in chkpwd
    ), f"unix_chkpwd must transition (Px), not inherit: {[r.raw for r in chkpwd]}"
    for rule in ("/etc/environment r,", "/etc/default/locale r,"):
        assert (
            rule in profile
        ), f"pam_env is `session required` and reads it: missing {rule}"


def test_profile_never_reads_shadow_directly():
    """The shadow read belongs to unix-chkpwd's profile, not to ours.

    Px hands the helper to the stock unix-chkpwd profile, which already carries
    `/etc/shadow r,`. Granting it here instead would put the password database inside the
    reach of a long-running network-facing service to save one exec rule.
    """
    profile = (PROFILE_DIR / "sek8s.system-manager").read_text()
    rules = [
        line.split("#", 1)[0].strip()
        for line in profile.splitlines()
        if not line.lstrip().startswith("#")
    ]
    offenders = [r for r in rules if r.startswith(("/etc/shadow", "/etc/gshadow"))]
    assert not offenders, (
        f"profile reads the shadow database directly: {offenders}. pam_unix reaches it "
        f"through unix_chkpwd Px; there is no reason for this profile to hold it."
    )


def test_cache_deletion_is_reachable_only_through_the_wrapper():
    """`rm` must live in the cache_rm child, never in the parent.

    cache-rm exists so a compromised system-manager cannot delete arbitrary paths: sudoers
    grants it INSTEAD of bare rm. Permitting /usr/bin/rm in the parent undoes that at the
    AppArmor layer — the wrapper's path checks are bypassable by just running rm. Deletion is
    privileged here because the cache holds model weights a chute pod wrote as uid 1000.
    """
    profile = (PROFILE_DIR / "sek8s.system-manager").read_text()
    parent, _, children = profile.partition("  profile ")

    assert (
        "/usr/local/bin/cache-rm cx -> cache_rm," in parent
    ), "cache-rm must transition to its child, not inherit the parent profile"
    assert not re.search(
        r"^\s*/usr/bin/rm\s", parent, re.M
    ), "the parent permits bare rm, which defeats the cache-rm wrapper"
    assert re.search(
        r"^\s*/usr/bin/rm\s+\w*x,", children, re.M
    ), "the cache_rm child cannot exec rm, so the wrapper's final exec fails"
    assert re.search(r"^\s*capability dac_override,", children, re.M), (
        "cache-rm deletes uid-1000-owned dirs as root; without dac_override in the child "
        "the unlink is denied even though the kernel granted root the capability"
    )


def test_k3s_binary_is_reachable_only_through_the_images_child():
    """`k3s` must live in the k3s_images child, never in the parent.

    /usr/local/bin/k3s is a multi-call binary: it is also kubectl, etcd, agent and server.
    Permitting its exec in the parent would give the long-running, network-facing FastAPI
    process full cluster admin to save a child profile. The wrapper exists to expose exactly
    four verbs (list/pull/rm/prune); the child is what makes that bound hold.

    Asserted through the rule reader, not substrings. The earlier version checked for the
    literal `/usr/local/bin/k3s mrix,` in the parent, which `rix`, a `/usr/local/bin/*`
    glob, or a brace alternation all walked straight past.
    """
    text = (PROFILE_DIR / "sek8s.system-manager").read_text()
    rules = ar.parse(text)

    assert not ar.can_exec(rules, "/usr/local/bin/k3s"), (
        "the PARENT profile permits exec of the k3s multi-call binary — that is kubectl "
        "and etcd too; it belongs in the k3s_images child"
    )
    helper = [
        r
        for r in ar.exec_rules(rules)
        if ar._matches(r.target, "/usr/local/bin/k3s-images-helper")
    ]
    assert helper and helper[0].exec_target == "k3s_images", (
        f"the images helper must TRANSITION into k3s_images, not inherit the parent: "
        f"{[r.raw for r in helper] or 'no exec rule at all'}"
    )

    # Reachable from the child, and only from it.
    assert ar.can_exec(rules, "/usr/local/bin/k3s", profile="k3s_images")
    # `ctr` in the data dir is a SYMLINK to k3s and AppArmor mediates the resolved target,
    # so the rule that matters names k3s. Pin the resolved path, not the symlink.
    assert ar.can_exec(
        rules, "/var/lib/rancher/k3s/data/abc123/bin/k3s", profile="k3s_images"
    ), "the child cannot exec the data-dir k3s that `ctr` resolves to"

    # The join token lives under server/. The long-running, network-facing parent and the
    # write-capable children must not reach it -- but disk_diag deliberately may: it holds
    # `/** r` so du/df can size ANY path the operator asks about, and a size is all they can
    # emit. That diagnostic reach is the reason the child exists, and is an accepted
    # exposure, not an oversight. Both spellings are checked because
    # setup-storage-bind-mounts.sh makes /cache/storage/k3s/server/token the same file.
    for prof in ({""} | ar.profiles_in(text)) - {"disk_diag"}:
        for alias in (
            "/var/lib/rancher/k3s/server/token",
            "/cache/storage/k3s/server/token",
        ):
            assert not ar.grants(rules, alias, "r", profile=prof), (
                f"profile {prof or '<parent>'} can read the k3s join token at {alias}; "
                f"only disk_diag may, and only to size it"
            )


def test_k3s_images_child_can_reach_the_disconnected_containerd_socket():
    """The child needs attach_disconnected in its own right — flags are not inherited.

    The service runs in a systemd sandbox mount namespace, so the socket surfaces to a child
    profile as the disconnected path "run/k3s/containerd/containerd.sock" (no leading slash)
    and the connect fails with "Failed name lookup - disconnected path". Under abi 4.0 the
    AF_UNIX connect is also mediated separately from the socket's file rule.
    """
    profile = (PROFILE_DIR / "sek8s.system-manager").read_text()
    child = profile.partition("profile k3s_images")[2].partition("\n  }")[0]

    assert "attach_disconnected" in profile.partition("profile k3s_images")[2][:60], (
        "k3s_images must declare attach_disconnected; a child does not inherit the "
        "parent's flags and the containerd socket is a disconnected path"
    )
    assert "/run/k3s/containerd/containerd.sock rw," in child
    assert "unix (connect, send, receive) type=stream," in child, (
        "abi 4.0 mediates the AF_UNIX connect separately; the file rule alone leaves ctr "
        "failing with 'connect: permission denied'"
    )
