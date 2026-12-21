"""Tests for 00-verify-secrets-encrypted.sh, the boot check that secrets and configmaps are sealed.

The datastore is new every boot, so every secret and configmap row k3s writes, including old
revisions, tombstones and old_value, is secretbox-sealed or empty. The fixtures copy the shapes a
real k3s v1.35 datastore produces under the guest's EncryptionConfiguration.

The step can run before k3s has written its first secret, so it waits for one; an unsealed row
fails at once, and no secret row by the deadline fails.
"""

import os
import re
import signal
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = (
    REPO / "ansible/guest/roles/k3s/files/cluster-init/00-verify-secrets-encrypted.sh"
)
POST_START = REPO / "ansible/guest/roles/k3s/files/k3s-post-start.sh"

SEALED = b"k8s:enc:secretbox:v1:key1:" + b"\x00\x10ciphertext"
PLAIN = b'{"apiVersion":"v1","kind":"Secret"}'
SECRET = "/registry/secrets/default/a"
CONFIGMAP = "/registry/configmaps/default/b"


def _state_db(tmp_path, rows):
    """rows: (name, value, old_value, deleted)."""
    db = tmp_path / "state.db"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode=WAL")  # as kine opens it
    conn.execute(
        "CREATE TABLE kine (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, "
        "deleted INTEGER DEFAULT 0, value BLOB, old_value BLOB)"
    )
    conn.executemany(
        "INSERT INTO kine (name, value, old_value, deleted) VALUES (?, ?, ?, ?)", rows
    )
    conn.commit()
    conn.close()
    return db


def _insert(db, row):
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO kine (name, value, old_value, deleted) VALUES (?, ?, ?, ?)", row
    )
    conn.commit()
    conn.close()


def _env(tmp_path, db, *, k3s_config=None, encryption_config=None, wait_seconds=None):
    k3s = tmp_path / "config.yaml"
    k3s.write_text(
        k3s_config
        if k3s_config is not None
        else 'kube-apiserver-arg:\n  - "encryption-provider-config=/run/chutes/enc.yaml"\n'
    )
    enc = tmp_path / "enc.yaml"
    enc.write_text(
        encryption_config
        if encryption_config is not None
        else "providers:\n  - secretbox:\n  - identity: {}\n"
    )
    env = {
        "PATH": "/usr/bin:/bin",
        "STATE_DB": str(db),
        "K3S_CONFIG": str(k3s),
        "ENCRYPTION_CONFIG": str(enc),
        "LOG_FILE": str(tmp_path / "log"),
    }
    if wait_seconds is not None:
        env["SECRET_WAIT_SECONDS"] = str(wait_seconds)
    return env


def _run(tmp_path, db, **kwargs):
    return subprocess.run(
        ["bash", str(SCRIPT)],
        env=_env(tmp_path, db, **kwargs),
        capture_output=True,
        text=True,
    )


def test_sealed_datastore_passes(tmp_path):
    db = _state_db(
        tmp_path,
        [
            (SECRET, SEALED, None, 0),
            (SECRET, SEALED, SEALED, 0),
            (CONFIGMAP, SEALED, None, 0),
            ("/registry/secrets/default/gone", None, SEALED, 1),
            ("/registry/pods/default/p", PLAIN, PLAIN, 0),
        ],
    )
    result = _run(tmp_path, db)
    assert result.returncode == 0, result.stdout
    assert "Verified" in result.stdout


@pytest.mark.parametrize(
    "row",
    [
        (SECRET, PLAIN, None, 0),
        (CONFIGMAP, PLAIN, None, 0),
        (SECRET, SEALED, PLAIN, 0),
        ("/registry/secrets/default/gone", PLAIN, SEALED, 1),
    ],
    ids=["live-secret", "live-configmap", "old-value", "tombstone"],
)
def test_any_unsealed_row_fails(tmp_path, row):
    db = _state_db(tmp_path, [(SECRET, SEALED, None, 0), row])
    result = _run(tmp_path, db)
    assert result.returncode == 1
    assert "encryption check failed" in result.stdout


def test_superseded_plaintext_revision_fails(tmp_path):
    db = _state_db(tmp_path, [(SECRET, PLAIN, None, 0), (SECRET, SEALED, PLAIN, 0)])
    assert _run(tmp_path, db).returncode == 1


def test_datastore_without_secrets_fails_after_the_wait(tmp_path):
    db = _state_db(tmp_path, [(CONFIGMAP, SEALED, None, 0)])
    start = time.monotonic()
    result = _run(tmp_path, db, wait_seconds=2)
    assert result.returncode == 1
    assert time.monotonic() - start >= 2
    assert "waiting up to 2s" in result.stdout
    assert "no secret rows" in result.stdout
    assert "Verified" not in result.stdout


def test_secret_row_without_a_value_does_not_count(tmp_path):
    db = _state_db(tmp_path, [(SECRET, None, None, 0), (CONFIGMAP, SEALED, None, 0)])
    result = _run(tmp_path, db, wait_seconds=1)
    assert result.returncode == 1
    assert "no secret rows" in result.stdout


def test_wait_fits_in_the_step_timeout():
    wait = re.search(r"SECRET_WAIT_SECONDS:-(\d+)", SCRIPT.read_text())
    timeout = re.search(r"MAX_SCRIPT_TIMEOUT:-(\d+)", POST_START.read_text())
    assert (
        "00-verify-secrets-encrypted.sh"
        not in POST_START.read_text().split("INIT_SCRIPT_TIMEOUTS=(")[1].split(")")[0]
    )
    assert int(wait.group(1)) + 30 < int(timeout.group(1))


def test_unsealed_row_fails_without_waiting(tmp_path):
    db = _state_db(tmp_path, [(CONFIGMAP, PLAIN, None, 0)])
    start = time.monotonic()
    result = _run(tmp_path, db, wait_seconds=60)
    assert result.returncode == 1
    assert time.monotonic() - start < 30
    assert "encryption check failed" in result.stdout
    assert "waiting" not in result.stdout


@pytest.mark.parametrize(
    "value, returncode, message",
    [(SEALED, 0, "Verified"), (PLAIN, 1, "encryption check failed")],
    ids=["sealed", "plaintext"],
)
def test_first_secret_written_while_waiting(tmp_path, value, returncode, message):
    """The fresh-datastore case: configmaps exist, k3s writes its first secret later."""
    db = _state_db(tmp_path, [(CONFIGMAP, SEALED, None, 0)])
    log = tmp_path / "log"
    proc = subprocess.Popen(
        ["bash", str(SCRIPT)],
        env=_env(tmp_path, db, wait_seconds=60),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 30
        while not (log.exists() and "waiting" in log.read_text()):
            assert proc.poll() is None, proc.stdout.read()
            assert time.monotonic() < deadline, "the script never started waiting"
            time.sleep(0.1)
        _insert(db, (SECRET, value, None, 0))
        out, _ = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
    assert proc.returncode == returncode, out
    assert message in out
    if returncode == 0:
        assert "First secret row written after" in out


def test_missing_datastore_fails(tmp_path):
    result = _run(tmp_path, tmp_path / "absent.db")
    assert result.returncode == 1
    assert "not found" in result.stdout


def test_apiserver_without_encryption_flag_fails(tmp_path):
    db = _state_db(tmp_path, [(SECRET, SEALED, None, 0)])
    result = _run(tmp_path, db, k3s_config="kube-apiserver-arg: []\n")
    assert result.returncode == 1
    assert "no encryption-provider-config" in result.stdout


def test_identity_only_encryption_config_fails(tmp_path):
    db = _state_db(tmp_path, [(SECRET, SEALED, None, 0)])
    result = _run(tmp_path, db, encryption_config="providers:\n  - identity: {}\n")
    assert result.returncode == 1
    assert "no secretbox provider" in result.stdout
