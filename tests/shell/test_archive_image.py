"""Tests for archive-image.sh and the archive step of publish-image.sh.

A directory stands in for the bucket: the stub rclone maps r2:chutes-tdx/<key> onto it, and the
stub aria2c maps https://vm.chutes.ai/<key> onto it, as vm.chutes.ai serves the bucket. Every
rclone call is logged, so tests can see what was uploaded or deleted and in what order.
"""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ARCHIVE = REPO / "guest-tools/scripts/archive-image.sh"
PUBLISH = REPO / "guest-tools/scripts/publish-image.sh"

RCLONE = r"""#!/usr/bin/env python3
import json, os, shutil, sys
bucket = os.environ["FAKE_BUCKET"]
with open(os.environ["RCLONE_LOG"], "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\n")
args = sys.argv[1:]  # remotes and paths are always the trailing arguments
def local(remote):
    # r2:chutes-tdx/<key> -> <bucket dir>/<key>
    _, _, key = remote.partition(":")[2].partition("/")
    return os.path.join(bucket, key)
cmd = args[0]
if cmd == "lsjson":
    d = local(args[-1])
    names = sorted(os.listdir(d)) if os.path.isdir(d) else []
    print(json.dumps([
        {"Name": n, "Size": os.path.getsize(os.path.join(d, n))}
        for n in names if os.path.isfile(os.path.join(d, n))
    ]))
elif cmd == "cat":
    sys.stdout.write(open(local(args[-1])).read())
elif cmd == "copyto":
    if os.environ.get("RCLONE_FAIL_UPLOAD"):
        sys.exit(1)
    dst = local(args[-1])
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(args[-2], dst)
elif cmd == "deletefile":
    os.remove(local(args[-1]))
else:
    sys.exit(f"stub rclone: unsupported {cmd}")
"""

ARIA2C = r"""#!/usr/bin/env python3
import os, shutil, sys
argv = sys.argv[1:]
d = argv[argv.index("-d") + 1]
o = argv[argv.index("-o") + 1]
url = argv[-1]
key = url.split("https://vm.chutes.ai/", 1)[1]
src = os.path.join(os.environ["FAKE_BUCKET"], key)
if not os.path.isfile(src):
    sys.exit(1)
os.makedirs(d, exist_ok=True)
data = open(src, "rb").read()
if os.environ.get("ARIA2C_CORRUPT") and key.endswith(".initrd"):
    data = data[:-1] + bytes([data[-1] ^ 1])
open(os.path.join(d, o), "wb").write(data)
"""

ARTIFACTS = {
    "qcow2": b"qcow2-bytes" * 10,
    "vmlinuz": b"kernel",
    "initrd": b"initrd-bytes",
    "cmdline": b"console=ttyS0",
}


@pytest.fixture
def env(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("rclone", RCLONE), ("aria2c", ARIA2C)):
        stub = bin_dir / name
        stub.write_text(body)
        stub.chmod(0o755)
    bucket = tmp_path / "bucket"
    bucket.mkdir()
    return {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "FAKE_BUCKET": str(bucket),
        "RCLONE_LOG": str(tmp_path / "rclone.log"),
    }


def _manifest(version, artifacts=ARTIFACTS):
    return json.dumps(
        {
            "artifacts": {
                role: {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
                for role, data in artifacts.items()
            },
            "debug": False,
            "firmware": {"OVMF.inteltdx.fd": "not-this-checkouts-firmware"},
            "version": version,
        }
    )


def _put_set(env, prefix, version, manifest=True):
    bucket = Path(env["FAKE_BUCKET"])
    for ext, data in ARTIFACTS.items():
        path = bucket / f"{prefix}.{ext}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    if manifest:
        (bucket / f"{prefix}.manifest.json").write_text(_manifest(version))


def _archive(env, *args, extra_env=None):
    return subprocess.run(
        ["bash", str(ARCHIVE), *args],
        env={**env, **(extra_env or {})},
        capture_output=True,
        text=True,
    )


def _objects(env, prefix=""):
    root = Path(env["FAKE_BUCKET"]) / prefix
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def _rclone_calls(env, cmd):
    log = Path(env["RCLONE_LOG"])
    lines = log.read_text().splitlines() if log.exists() else []
    return [line for line in lines if line.split()[0] == cmd]


def test_live_set_is_archived_under_its_manifest_version(env):
    _put_set(env, "tdx-guest", "1.6.0")
    result = _archive(env)
    assert result.returncode == 0, result.stderr
    assert _objects(env, "archive/1.6.0") == [
        "tdx-guest.cmdline",
        "tdx-guest.initrd",
        "tdx-guest.manifest.json",
        "tdx-guest.qcow2",
        "tdx-guest.vmlinuz",
    ]
    # The live set is untouched, and its manifest is uploaded last.
    assert "tdx-guest.qcow2" in _objects(env)
    assert _rclone_calls(env, "copyto")[-1].endswith(
        "archive/1.6.0/tdx-guest.manifest.json"
    )
    assert not _rclone_calls(env, "deletefile")


def test_old_layout_is_moved_with_delete_source(env):
    _put_set(env, "tdx-guest-1.4.0/tdx-guest", "1.4.0")
    result = _archive(
        env,
        "--from",
        "tdx-guest-1.4.0/tdx-guest",
        "--version",
        "1.4.0",
        "--delete-source",
    )
    assert result.returncode == 0, result.stderr
    assert len(_objects(env, "archive/1.4.0")) == 5
    assert not _objects(env, "tdx-guest-1.4.0")


def test_set_without_manifest_archives_its_qcow2(env):
    (Path(env["FAKE_BUCKET"]) / "tdx-guest-1.3.0.qcow2").write_bytes(b"old-qcow2")
    result = _archive(
        env, "--from", "tdx-guest-1.3.0.qcow2", "--version", "1.3.0", "--delete-source"
    )
    assert result.returncode == 0, result.stderr
    assert _objects(env, "archive/1.3.0") == ["tdx-guest.qcow2"]
    assert not (Path(env["FAKE_BUCKET"]) / "tdx-guest-1.3.0.qcow2").exists()


def test_set_without_manifest_needs_a_version(env):
    (Path(env["FAKE_BUCKET"]) / "tdx-guest-1.3.0.qcow2").write_bytes(b"old-qcow2")
    result = _archive(env, "--from", "tdx-guest-1.3.0")
    assert result.returncode == 2
    assert "--version is required" in result.stderr


def test_corrupt_download_is_not_uploaded_or_deleted(env):
    _put_set(env, "tdx-guest-1.4.0/tdx-guest", "1.4.0")
    result = _archive(
        env,
        "--from",
        "tdx-guest-1.4.0/tdx-guest",
        "--delete-source",
        extra_env={"ARIA2C_CORRUPT": "1"},
    )
    assert result.returncode != 0
    assert "sha256 mismatch" in result.stderr
    assert not _objects(env, "archive")
    assert len(_objects(env, "tdx-guest-1.4.0")) == 5


def test_manifest_version_must_match(env):
    _put_set(env, "tdx-guest", "1.6.0")
    result = _archive(env, "--version", "1.5.0")
    assert result.returncode == 1
    assert "is version '1.6.0', not 1.5.0" in result.stderr
    assert not _rclone_calls(env, "copyto")


def test_missing_artifact_in_a_manifest_set_fails(env):
    _put_set(env, "tdx-guest", "1.6.0")
    (Path(env["FAKE_BUCKET"]) / "tdx-guest.initrd").unlink()
    result = _archive(env)
    assert result.returncode == 1
    assert "tdx-guest.initrd not found" in result.stderr


def test_live_set_cannot_be_deleted(env):
    _put_set(env, "tdx-guest", "1.6.0")
    result = _archive(env, "--delete-source")
    assert result.returncode == 2
    assert len(_objects(env)) == 5


def test_already_archived_set_is_not_uploaded_again(env):
    _put_set(env, "tdx-guest", "1.6.0")
    _put_set(env, "archive/1.6.0/tdx-guest", "1.6.0")
    result = _archive(env)
    assert result.returncode == 0, result.stderr
    assert "nothing to upload" in result.stdout
    assert not _rclone_calls(env, "copyto")


def test_conflicting_archive_is_left_alone(env):
    _put_set(env, "tdx-guest", "1.6.0")
    conflict = Path(env["FAKE_BUCKET"]) / "archive/1.6.0/tdx-guest.qcow2"
    conflict.parent.mkdir(parents=True)
    conflict.write_bytes(b"something else")
    result = _archive(env)
    assert result.returncode == 1
    assert "does not match the source" in result.stderr
    assert conflict.read_bytes() == b"something else"


def test_failed_upload_deletes_nothing(env):
    _put_set(env, "tdx-guest-1.4.0/tdx-guest", "1.4.0")
    result = _archive(
        env,
        "--from",
        "tdx-guest-1.4.0/tdx-guest",
        "--delete-source",
        extra_env={"RCLONE_FAIL_UPLOAD": "1"},
    )
    assert result.returncode != 0
    assert not _rclone_calls(env, "deletefile")
    assert len(_objects(env, "tdx-guest-1.4.0")) == 5


def _publish_tree(tmp_path, version):
    """A copy of the repo pieces publish-image.sh reads, with one built image set."""
    root = tmp_path / "repo"
    (root / "guest-tools/scripts").mkdir(parents=True)
    (root / "ansible/guest").mkdir(parents=True)
    (root / "ansible/guest/VERSION").write_text(f"{version}\n")
    script = root / "guest-tools/scripts/publish-image.sh"
    script.write_text(PUBLISH.read_text())
    (root / "src").mkdir()
    (root / "src/chutes-cvm").symlink_to(REPO / "src/chutes-cvm")
    for variant in (version, f"{version}-debug"):
        set_dir = root / "guest-tools/image/prod" / variant
        set_dir.mkdir(parents=True)
        for ext, data in ARTIFACTS.items():
            (set_dir / f"{variant}.{ext}").write_bytes(data)
    return script


def test_publish_archives_a_production_set_first(tmp_path, env):
    script = _publish_tree(tmp_path, "1.6.1")
    result = subprocess.run(
        ["bash", str(script)], env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    uploads = [line.split()[-1] for line in _rclone_calls(env, "copyto")]
    archive = [u for u in uploads if "/archive/1.6.1/" in u]
    live = [u for u in uploads if "/archive/" not in u]
    assert len(archive) == len(live) == 5
    assert uploads.index(archive[-1]) < uploads.index(live[0])
    assert archive[-1].endswith("tdx-guest.manifest.json")
    assert live[-1].endswith("tdx-guest.manifest.json")


def test_publish_does_not_archive_a_debug_set(tmp_path, env):
    script = _publish_tree(tmp_path, "1.6.1")
    result = subprocess.run(
        ["bash", str(script), "--debug"], env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    uploads = [line.split()[-1] for line in _rclone_calls(env, "copyto")]
    assert len(uploads) == 5
    assert not [u for u in uploads if "/archive/" in u]
