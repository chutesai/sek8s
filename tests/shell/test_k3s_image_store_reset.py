"""k3s-image-store-reset.sh: before k3s starts, the image store keeps only content whose sha256
matches its name and image records that point at the digest they are named for, and loses every
container record and unpacked layer. A store reached through a symlink is refused.

The script runs as a copy with its fixed paths under tmp_path. A stub k3s "extracts" a bundle whose
containerd idles and whose ctr acts on state files: one container id per line in containers, one
"<key> <parent>" per line in snapshots, one "<name> <target digest>" per line in images. Each ctr
call is recorded.
"""

import hashlib

import pytest
from conftest import REPO

SCRIPT = REPO / "ansible/guest/roles/k3s/files/k3s-image-store-reset.sh"

CTR_STUB = r"""#!/usr/bin/env bash
# drop --address <sock> --namespace <ns>
shift 4
echo "$*" >> "$STATE/calls"
case "$1 $2" in
  "version ") [ -e "$STATE/down" ] && exit 1; exit 0 ;;
  "content rm") exit 0 ;;
  "images ls")
    echo "REF TYPE DIGEST SIZE PLATFORMS LABELS"
    awk '{ print $1, "application/vnd.oci.image.index.v1+json", $2, "1 MiB", "linux/amd64", "-" }' \
      "$STATE/images" ;;
  "images rm") grep -v "^$3 " "$STATE/images" > "$STATE/images.new"; mv "$STATE/images.new" "$STATE/images" ;;
  "containers ls") cat "$STATE/containers" ;;
  "containers rm") sed -i "/^$3\$/d" "$STATE/containers" ;;
  "snapshots ls")
    echo "KEY PARENT KIND"
    awk '{ print $1, ($2 == "-" ? "" : $2), "Committed" }' "$STATE/snapshots" ;;
  "snapshots rm")
    [ "$3" = "${FAIL_SNAPSHOT:-none}" ] && exit 1
    sed -i "/^$3 /d" "$STATE/snapshots" ;;
  *) [ "$1" = version ] && exit 0 ;;
esac
"""

K3S_STUB = r"""#!/usr/bin/env bash
# Extract: a bundle with an idle containerd and the ctr stub.
mkdir -p "$DATA/bundle/bin"
printf '#!/usr/bin/env bash\n[ -e "$STATE/down" ] && exit 1\nexec sleep 300\n' > "$DATA/bundle/bin/containerd"
cp "$CTR_SOURCE" "$DATA/bundle/bin/ctr"
chmod +x "$DATA/bundle/bin/containerd" "$DATA/bundle/bin/ctr"
ln -sfn "$DATA/bundle" "$DATA/current"
"""


def _blob(blobs, content, name=None):
    digest = hashlib.sha256(content).hexdigest()
    (blobs / (name or digest)).write_bytes(content)
    return name or digest


@pytest.fixture
def store(shell):
    root = shell.tmp / "containerd"
    meta = root / "io.containerd.metadata.v1.bolt"
    meta.mkdir(parents=True)
    (meta / "meta.db").write_text("db")
    blobs = root / "io.containerd.content.v1.content/blobs/sha256"
    blobs.mkdir(parents=True)
    snapshotter = root / "io.containerd.snapshotter.v1.overlayfs"
    (snapshotter / "snapshots/1/fs").mkdir(parents=True)
    (snapshotter / "metadata.db").write_text("db")
    state = shell.tmp / "state"
    state.mkdir()
    (state / "containers").write_text("")
    (state / "snapshots").write_text("")
    (state / "images").write_text("")
    data = shell.tmp / "data"

    ctr_source = shell.tmp / "ctr-stub"
    ctr_source.write_text(CTR_STUB)
    k3s = shell.tmp / "k3s"
    k3s.write_text(K3S_STUB)
    k3s.chmod(0o755)

    replacements = {
        "K3S=/usr/local/bin/k3s": f"K3S={k3s}",
        "DATA_DIR=/var/lib/rancher/k3s/data": f"DATA_DIR={data}",
        "ROOT=/var/lib/rancher/k3s/agent/containerd": f"ROOT={root}",
        "RUN=/run/k3s-image-store-reset": f"RUN={shell.tmp / 'run'}",
    }
    text = SCRIPT.read_text()
    for old, new in replacements.items():
        assert old in text, old
        text = text.replace(old, new)
    script = shell.tmp / "k3s-image-store-reset.sh"
    script.write_text(text)

    def _run(**env):
        result = shell.run(
            str(script),
            env={
                "STATE": str(state),
                "DATA": str(data),
                "CTR_SOURCE": str(ctr_source),
                **env,
            },
        )
        calls = (
            (state / "calls").read_text().splitlines()
            if (state / "calls").exists()
            else []
        )
        changes = ("content rm", "images rm", "containers rm", "snapshots rm")
        return result, [c for c in calls if c.startswith(changes)]

    _run.root, _run.blobs, _run.state = root, blobs, state
    _run.snapshotter = snapshotter
    return _run


def test_nothing_is_done_before_the_store_exists(store):
    (store.root / "io.containerd.metadata.v1.bolt/meta.db").unlink()

    result, calls = store()

    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == []
    assert store.snapshotter.exists()


def test_content_whose_sha256_does_not_match_its_name_is_removed(store):
    good = _blob(store.blobs, b"layer")
    bad = _blob(store.blobs, b"altered", name=hashlib.sha256(b"original").hexdigest())

    result, calls = store()

    assert result.returncode == 0, result.stdout + result.stderr
    assert calls == [f"content rm sha256:{bad}"]
    assert f"sha256:{good}" not in " ".join(calls)


def test_every_container_record_and_snapshot_is_removed_children_first(store):
    (store.state / "containers").write_text("c1\nc2\n")
    (store.state / "snapshots").write_text("base -\nmid base\ntop mid\nother base\n")

    result, calls = store()

    assert result.returncode == 0, result.stdout + result.stderr
    assert calls[:2] == ["containers rm c1", "containers rm c2"]
    removed = [c.split()[-1] for c in calls if c.startswith("snapshots rm")]
    assert sorted(removed) == ["base", "mid", "other", "top"]
    assert removed.index("top") < removed.index("mid") < removed.index("base")
    assert removed.index("other") < removed.index("base")
    assert not store.snapshotter.exists()
    assert (
        "Removed 0 mismatched blob(s), 0 mismatched image record(s), 2 container record(s)"
        " and 4 snapshot(s)" in result.stdout
    )


def test_a_snapshot_that_cannot_be_removed_stops_k3s_and_keeps_the_layers(store):
    (store.state / "snapshots").write_text("base -\ntop base\n")

    result, _ = store(FAIL_SNAPSHOT="top")

    assert result.returncode == 1
    assert "could not remove snapshot top" in result.stdout
    assert store.snapshotter.exists()


def test_a_containerd_that_fails_to_start_stops_k3s(store):
    (store.state / "down").write_text("")

    result, calls = store()

    assert result.returncode == 1
    assert "containerd exited" in result.stdout
    assert calls == []
    assert store.snapshotter.exists()


def test_a_blob_entry_that_is_not_a_regular_file_is_removed_without_following_it(store):
    good = _blob(store.blobs, b"manifest")
    linked = hashlib.sha256(b"pinned manifest").hexdigest()
    (store.blobs / linked).symlink_to(store.blobs / good)
    (store.blobs / "nested").mkdir()

    result, calls = store()

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"content rm sha256:{linked}" in calls
    assert not (store.blobs / linked).is_symlink()
    assert not (store.blobs / "nested").exists()
    assert (store.blobs / good).read_bytes() == b"manifest"
    assert f"content rm sha256:{good}" not in calls


@pytest.mark.parametrize("redirected", ["root", "blobs"])
def test_a_store_reached_through_a_symlink_stops_k3s(store, redirected):
    path = store.root if redirected == "root" else store.blobs
    real = path.with_name(path.name + ".real")
    path.rename(real)
    path.symlink_to(real)

    result, calls = store()

    assert result.returncode == 1
    assert "is reached through a symlink" in result.stdout
    assert calls == []


def test_an_image_record_named_for_a_digest_must_point_at_it(store):
    pinned, other = "sha256:" + "a" * 64, "sha256:" + "b" * 64
    (store.state / "images").write_text(
        f"registry.example/app@{pinned} {pinned}\n"
        f"registry.example/forged@{pinned} {other}\n"
        f"registry.example/app:1.0 {other}\n"
    )

    result, calls = store()

    assert result.returncode == 0, result.stdout + result.stderr
    assert [c for c in calls if c.startswith("images rm")] == [
        f"images rm registry.example/forged@{pinned}"
    ]
    assert "1 mismatched image record(s)" in result.stdout
