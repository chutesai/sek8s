"""97-prune-sandbox-images.sh: sandbox images other than the configured one are removed from
the image store; everything else is kept and the script always exits 0."""

import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = "ansible/guest/roles/k3s/files/cluster-init/97-prune-sandbox-images.sh"
REPO_NAME = "docker.io/rancher/mirrored-pause"
NEW = "sha256:" + "a" * 64
OLD = "sha256:" + "b" * 64
OTHER = "sha256:" + "c" * 64

HEADER = "REF TYPE DIGEST SIZE PLATFORMS LABELS"


def _row(ref, digest):
    return f"{ref} application/vnd.oci.image.index.v1+json {digest} 300.0 KiB linux/amd64 -"


def _setup(shell, rows, sandbox=f"{REPO_NAME}@{NEW}", ls_rc=0):
    tmpl = shell.tmp / "config.toml.tmpl"
    tmpl.write_text(f'[plugins]\n      sandbox = "{sandbox}"\n')
    listing = shell.tmp / "listing"
    listing.write_text("\n".join([HEADER, *rows]) + "\n")
    calls = shell.tmp / "calls"
    shell.stub(
        "k3s",
        f"""echo "$*" >> "{calls}"
if [ "$5" = "ls" ]; then cat "{listing}"; exit {ls_rc}; fi
exit 0
""",
    )
    return tmpl, calls


def _run(shell, tmpl):
    env = dict(os.environ)
    env["PATH"] = f"{shell.bin}{os.pathsep}{env['PATH']}"
    env["LOG_FILE"] = str(shell.tmp / "log")
    return subprocess.run(
        ["bash", str(REPO / SCRIPT), str(tmpl)], env=env, capture_output=True, text=True
    )


def _removed(calls):
    lines = calls.read_text().splitlines() if calls.exists() else []
    return [line.split(" rm ", 1)[1] for line in lines if " rm " in line]


def test_previous_sandbox_image_is_removed_under_every_name(shell):
    tmpl, calls = _setup(
        shell,
        [
            _row(f"{REPO_NAME}:3.6", OLD),
            _row(f"{REPO_NAME}@{OLD}", OLD),
            _row("sha256:" + "d" * 64, OLD),
            _row(f"{REPO_NAME}:3.10", NEW),
            _row(f"{REPO_NAME}@{NEW}", NEW),
            _row("sha256:" + "e" * 64, NEW),
            _row("quay.io/prometheus/prometheus@" + OTHER, OTHER),
        ],
    )

    result = _run(shell, tmpl)

    assert result.returncode == 0, result.stderr
    assert sorted(_removed(calls)) == sorted(
        [f"{REPO_NAME}:3.6", f"{REPO_NAME}@{OLD}", "sha256:" + "d" * 64]
    )


def test_nothing_is_removed_when_only_the_configured_image_is_present(shell):
    tmpl, calls = _setup(
        shell,
        [
            _row(f"{REPO_NAME}:3.6", NEW),
            _row(f"{REPO_NAME}@{NEW}", NEW),
            _row("quay.io/prometheus/prometheus@" + OTHER, OTHER),
        ],
    )

    result = _run(shell, tmpl)

    assert result.returncode == 0, result.stderr
    assert _removed(calls) == []


def test_nothing_is_removed_when_the_configured_image_is_not_in_the_store(shell):
    tmpl, calls = _setup(shell, [_row(f"{REPO_NAME}:3.6", OLD)])

    result = _run(shell, tmpl)

    assert result.returncode == 0, result.stderr
    assert _removed(calls) == []


def test_sandbox_reference_without_a_digest_is_skipped(shell):
    tmpl, calls = _setup(
        shell, [_row(f"{REPO_NAME}:3.6", OLD)], sandbox="rancher/mirrored-pause:3.6"
    )

    result = _run(shell, tmpl)

    assert result.returncode == 0, result.stderr
    assert not calls.exists()


def test_unreadable_image_store_still_exits_zero(shell):
    tmpl, calls = _setup(shell, [], ls_rc=1)

    result = _run(shell, tmpl)

    assert result.returncode == 0, result.stderr
    assert _removed(calls) == []


def test_missing_template_still_exits_zero(shell):
    _, calls = _setup(shell, [])

    result = _run(shell, shell.tmp / "absent.tmpl")

    assert result.returncode == 0, result.stderr
    assert not calls.exists()
