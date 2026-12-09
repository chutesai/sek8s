"""luks_header_allowed accepts only the LUKS2 header layout this image writes.

The storage, cache and root volume headers live on host-held files, so each is checked before
luksOpen. cryptsetup is stubbed to print a header's JSON metadata; the baseline mirrors a root
header written by the image build (cryptsetup 2.7.0 defaults).
"""

import copy
import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
HELPERS = REPO / "ansible/guest/roles/prepare-boot-image/files/initramfs/luks-helpers"

pytestmark = pytest.mark.skipif(
    shutil.which("jq") is None, reason="jq is not installed"
)

FIRST_BOOT = {"type": "chutes-first-boot", "keyslots": [], "version": "1.6.0"}

BASELINE = {
    "keyslots": {
        "0": {
            "type": "luks2",
            "key_size": 64,
            "af": {"type": "luks1", "stripes": 4000, "hash": "sha256"},
            "area": {
                "type": "raw",
                "offset": "32768",
                "size": "258048",
                "encryption": "aes-xts-plain64",
                "key_size": 64,
            },
            "kdf": {"type": "argon2id", "time": 4, "memory": 1048576, "cpus": 4},
        }
    },
    "tokens": {},
    "segments": {
        "0": {
            "type": "crypt",
            "offset": "16777216",
            "size": "dynamic",
            "iv_tweak": "0",
            "encryption": "aes-xts-plain64",
            "sector_size": 512,
        }
    },
    "digests": {
        "0": {
            "type": "pbkdf2",
            "keyslots": ["0"],
            "segments": ["0"],
            "hash": "sha256",
            "iterations": 1000,
        }
    },
    "config": {"json_size": "12288", "keyslots_size": "16744448"},
}


def _allowed(tmp_path, header, token_type="", luks2=True) -> bool:
    meta = tmp_path / "meta.json"
    meta.write_text(json.dumps(header))
    script = f"""
cryptsetup() {{
    case "$1" in
        isLuks) {"return 0" if luks2 else "return 1"} ;;
        luksDump) cat {meta} ;;
    esac
}}
. {HELPERS}
luks_header_allowed /dev/vdx {token_type}
"""
    return subprocess.run(["bash", "-c", script], capture_output=True).returncode == 0


def _with(path, value):
    header = copy.deepcopy(BASELINE)
    node = header
    for key in path[:-1]:
        node = node[key]
    if value is None:
        node.pop(path[-1])
    else:
        node[path[-1]] = value
    return header


def test_image_written_header_is_allowed(tmp_path):
    assert _allowed(tmp_path, BASELINE)


@pytest.mark.parametrize(
    "header",
    [
        _with(["segments", "0", "sector_size"], 4096),
        _with(
            ["keyslots", "0", "kdf"],
            {"type": "pbkdf2", "hash": "sha256", "iterations": 1},
        ),
        _with(["keyslots", "1"], copy.deepcopy(BASELINE["keyslots"]["0"])),
    ],
    ids=["4k-sectors", "pbkdf2-keyslot", "two-keyslots"],
)
def test_other_image_written_variants_are_allowed(tmp_path, header):
    assert _allowed(tmp_path, header)


def test_first_boot_token_is_allowed_on_root(tmp_path):
    header = _with(["tokens", "15"], FIRST_BOOT)

    assert _allowed(tmp_path, header, "chutes-first-boot")


@pytest.mark.parametrize(
    "header, token_type",
    [
        (_with(["tokens", "15"], FIRST_BOOT), ""),
        (
            _with(["tokens", "3"], {"type": "luks2-keyring", "keyslots": ["0"]}),
            "chutes-first-boot",
        ),
        (
            _with(["tokens", "15"], {**FIRST_BOOT, "keyslots": ["0"]}),
            "chutes-first-boot",
        ),
    ],
    ids=[
        "first-boot-token-on-data-volume",
        "other-token-on-root",
        "token-bound-to-keyslot",
    ],
)
def test_unexpected_tokens_are_refused(tmp_path, header, token_type):
    assert not _allowed(tmp_path, header, token_type)


@pytest.mark.parametrize(
    "path, value",
    [
        (["segments", "0", "encryption"], "cipher_null-ecb"),
        (["segments", "0", "encryption"], "aes-cbc-essiv:sha256"),
        (["segments", "0", "type"], "linear"),
        (["segments", "0", "integrity"], {"type": "hmac(sha256)"}),
        (["segments", "0", "sector_size"], 1024),
        (["segments", "1"], copy.deepcopy(BASELINE["segments"]["0"])),
        (["segments", "0", "offset"], "0"),
        (["segments", "0", "offset"], "32768"),
        (["segments", "0", "size"], "1048576"),
        (["keyslots", "0", "area", "encryption"], "cipher_null-ecb"),
        (["keyslots", "0", "area", "key_size"], 32),
        (["keyslots", "0", "af", "hash"], "sha1"),
        (["keyslots", "0", "type"], "reencrypt"),
        (["digests", "0", "hash"], "sha1"),
        (["config", "requirements"], {"mandatory": ["online-reencrypt-v2"]}),
        (["config", "flags"], ["allow-discards"]),
        (["keyslots"], {}),
    ],
    ids=[
        "null-cipher-segment",
        "cbc-segment",
        "linear-segment",
        "integrity-segment",
        "odd-sector-size",
        "second-segment",
        "offset-over-the-header",
        "other-offset",
        "fixed-size",
        "null-cipher-keyslot",
        "short-keyslot-key",
        "sha1-af",
        "reencrypt-keyslot",
        "sha1-digest",
        "reencrypt-requirement",
        "flags",
        "no-keyslots",
    ],
)
def test_other_layouts_are_refused(tmp_path, path, value):
    assert not _allowed(tmp_path, _with(path, value))


def test_luks1_is_refused(tmp_path):
    assert not _allowed(tmp_path, BASELINE, luks2=False)


def test_unparsable_metadata_is_refused(tmp_path):
    meta = tmp_path / "meta.json"
    meta.write_text("not json")
    script = f"""
cryptsetup() {{ case "$1" in isLuks) return 0 ;; luksDump) cat {meta} ;; esac; }}
. {HELPERS}
luks_header_allowed /dev/vdx
"""
    assert subprocess.run(["bash", "-c", script], capture_output=True).returncode != 0


def _open_checked(tmp_path, device_header, backup_ok=True, open_ok=True):
    """Run luks_open_checked with cryptsetup stubbed: the device holds ``device_header``,
    luksHeaderBackup copies it out and luksDump reads whichever path it is given."""
    device = tmp_path / "device.json"
    device.write_text(json.dumps(device_header))
    log = tmp_path / "open.log"
    copies = tmp_path / "run"
    script = f"""
LUKS_HEADER_DIR={copies}
cryptsetup() {{
    case "$1" in
        luksHeaderBackup) {"cp \"$2\" \"$4\"" if backup_ok else "return 1"} ;;
        isLuks) return 0 ;;
        luksDump) cat "$3" ;;
        luksOpen) printf '%s|%s\\n' "$*" "$(cat)" >> {log}; {"return 0" if open_ok else "return 1"} ;;
    esac
}}
. {HELPERS}
luks_open_checked {device} storage-crypt s3cret
"""
    rc = subprocess.run(["bash", "-c", script], capture_output=True).returncode
    opens = log.read_text().splitlines() if log.exists() else []
    return rc, opens, sorted(p.name for p in copies.iterdir())


def test_open_uses_the_checked_copy_as_a_detached_header(tmp_path):
    rc, opens, kept = _open_checked(tmp_path, BASELINE)

    assert rc == 0
    assert len(opens) == 1
    args, key = opens[0].split("|")
    assert key == "s3cret"
    header = str(tmp_path / "run" / "storage-crypt")
    device = str(tmp_path / "device.json")
    assert f"luksOpen --header {header} {device} storage-crypt " in args + " "
    assert kept == ["storage-crypt"]
    assert json.loads((tmp_path / "run" / "storage-crypt").read_text()) == BASELINE


def test_refused_header_is_never_opened(tmp_path):
    header = _with(["segments", "0", "encryption"], "cipher_null-ecb")

    rc, opens, kept = _open_checked(tmp_path, header)

    assert (rc, opens, kept) == (2, [], [])


def test_header_that_cannot_be_copied_is_never_opened(tmp_path):
    rc, opens, kept = _open_checked(tmp_path, BASELINE, backup_ok=False)

    assert (rc, opens, kept) == (2, [], [])


def test_failed_open_is_reported_apart_from_a_refused_header(tmp_path):
    rc, opens, kept = _open_checked(tmp_path, BASELINE, open_ok=False)

    assert (rc, len(opens), kept) == (1, 1, [])
