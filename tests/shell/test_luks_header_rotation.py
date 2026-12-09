"""Keyslot and token changes are made to the header copy a volume was opened from.

After luks_open_checked, every luks_header_* helper changes a scratch copy of the kept header
and writes it to the device with luksHeaderRestore; the device's own header is not read again.
cryptsetup is stubbed: headers are JSON files and each command edits or copies them.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_luks_header_allowed import BASELINE

REPO = Path(__file__).resolve().parents[2]
HELPERS = REPO / "ansible/guest/roles/prepare-boot-image/files/initramfs/luks-helpers"

pytestmark = pytest.mark.skipif(
    shutil.which("jq") is None, reason="jq is not installed"
)

NULL_CIPHER = {
    **BASELINE,
    "segments": {"0": {**BASELINE["segments"]["0"], "encryption": "cipher_null-ecb"}},
}

STUB = r"""
_edit() { jq "$1" "$2" > "$2.tmp" && mv "$2.tmp" "$2"; }
cryptsetup() {
    printf '%s\n' "$*" >> "$CALLS"
    case "$1" in
        luksHeaderBackup) cp "$2" "$4" ;;
        isLuks) return 0 ;;
        luksDump) cat "$3" ;;
        luksOpen) cat > /dev/null ;;
        luksAddKey) _edit '.keyslots["9"] = .keyslots["0"]' "$2" ;;
        luksRemoveKey) _edit 'del(.keyslots["9"])' "$2" ;;
        luksKillSlot) [ "$4" = "$FAIL_SLOT" ] && return 1; _edit "del(.keyslots[\"$4\"])" "$3" ;;
        token) _edit "del(.tokens[\"$5\"])" "$3" ;;
        luksHeaderRestore) [ -n "$FAIL_RESTORE" ] && return 1; cp "$4" "$2" ;;
    esac
}
"""


@pytest.fixture
def volume(tmp_path):
    header = {
        **BASELINE,
        "tokens": {"15": {"type": "chutes-first-boot", "keyslots": []}},
    }
    device = tmp_path / "device.json"
    device.write_text(json.dumps(header))
    return tmp_path, device


def _run(tmp_path, device, steps, fail_restore=False, fail_slot=""):
    calls = tmp_path / "calls.log"
    copies = tmp_path / "run"
    script = f"""
CALLS={calls} LUKS_HEADER_DIR={copies} FAIL_SLOT={fail_slot} FAIL_RESTORE={"1" if fail_restore else ""}
{STUB}
. {HELPERS}
luks_open_checked {device} vol cur chutes-first-boot || exit 90
: > {calls}
{steps}
"""
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    lines = calls.read_text().splitlines() if calls.exists() else []
    return result, lines, copies / "vol"


def _header(path):
    return json.loads(Path(path).read_text())


def test_rotation_writes_the_copy_back_and_reads_nothing_from_the_device(volume):
    tmp_path, device = volume

    result, calls, copy = _run(
        tmp_path,
        device,
        f"""
luks_header_remove_token vol {device} 15 || exit 1
old=$(luks_header_slots vol)
luks_header_add_key vol {device} cur nxt || exit 2
luks_header_kill_slots vol {device} nxt $old || exit 3
""",
    )

    assert result.returncode == 0, result.stderr
    assert _header(device) == _header(copy)
    assert set(_header(device)["keyslots"]) == {"9"}
    assert _header(device)["tokens"] == {}
    touching_device = [c for c in calls if str(device) in c]
    assert [c.split()[0] for c in touching_device] == ["luksHeaderRestore"] * 3


def test_a_header_changed_on_the_device_after_the_open_is_overwritten(volume):
    tmp_path, device = volume

    result, _, copy = _run(
        tmp_path,
        device,
        f"""
printf '%s' '{json.dumps(NULL_CIPHER)}' > {device}
luks_header_add_key vol {device} cur nxt
""",
    )

    assert result.returncode == 0, result.stderr
    assert _header(device)["segments"]["0"]["encryption"] == "aes-xts-plain64"
    assert _header(device) == _header(copy)


def test_a_failed_write_back_leaves_the_copy_as_it_was(volume):
    tmp_path, device = volume
    before = device.read_text()

    result, _, copy = _run(
        tmp_path, device, f"luks_header_add_key vol {device} cur nxt", fail_restore=True
    )

    assert result.returncode == 1
    assert json.loads(before) == _header(copy) == _header(device)
    assert sorted(p.name for p in copy.parent.iterdir()) == ["vol"]


def test_a_copy_that_cannot_be_replaced_fails_the_change(volume):
    tmp_path, device = volume
    # mv fails only when replacing the kept copy; the stub's own edits still work.
    fail_mv = 'mv() { [ "$3" = "$LUKS_HEADER_DIR/vol" ] && return 1; command mv "$@"; }'

    result, _, _ = _run(
        tmp_path, device, f"{fail_mv}\nluks_header_add_key vol {device} cur nxt"
    )

    assert result.returncode == 1


def test_slots_are_written_back_only_when_every_kill_succeeded(volume):
    tmp_path, device = volume

    result, calls, copy = _run(
        tmp_path,
        device,
        f"""
luks_header_add_key vol {device} cur nxt || exit 2
luks_header_kill_slots vol {device} nxt 0 7
""",
        fail_slot="7",
    )

    assert result.returncode == 1
    assert set(_header(copy)["keyslots"]) == {"0", "9"}
    assert _header(device) == _header(copy)
    assert [c.split()[0] for c in calls].count("luksHeaderRestore") == 1


def test_a_rollback_removes_the_added_slot_from_the_device(volume):
    tmp_path, device = volume

    result, _, copy = _run(
        tmp_path,
        device,
        f"""
luks_header_add_key vol {device} cur nxt || exit 2
luks_header_remove_key vol {device} nxt
""",
    )

    assert result.returncode == 0, result.stderr
    assert set(_header(device)["keyslots"]) == {"0"}
    assert _header(device) == _header(copy)


def test_discard_removes_every_kept_copy(volume):
    tmp_path, device = volume

    result, _, copy = _run(tmp_path, device, "luks_header_discard_all")

    assert result.returncode == 0
    assert not copy.parent.exists()


def test_a_change_without_a_kept_copy_is_refused(volume):
    tmp_path, device = volume

    result, calls, _ = _run(
        tmp_path,
        device,
        f"luks_header_discard_all; luks_header_add_key vol {device} cur nxt",
    )

    assert result.returncode == 1
    assert calls == []
