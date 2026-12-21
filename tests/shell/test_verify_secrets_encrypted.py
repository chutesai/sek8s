"""Tests for 04-verify-secrets-encrypted.sh, the boot check that secrets and configmaps are sealed.

The datastore is new every boot, so every secret and configmap row k3s writes, including old
revisions, tombstones and old_value, is secretbox-sealed or empty. The fixtures copy the shapes a
real k3s v1.35 datastore produces under the guest's EncryptionConfiguration.
"""

import sqlite3
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = (
    REPO / "ansible/guest/roles/k3s/files/cluster-init/04-verify-secrets-encrypted.sh"
)

SEALED = b"k8s:enc:secretbox:v1:key1:" + b"\x00\x10ciphertext"
PLAIN = b'{"apiVersion":"v1","kind":"Secret"}'
SECRET = "/registry/secrets/default/a"
CONFIGMAP = "/registry/configmaps/default/b"


def _state_db(tmp_path, rows):
    """rows: (name, value, old_value, deleted)."""
    db = tmp_path / "state.db"
    conn = sqlite3.connect(db)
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


def _run(tmp_path, db, *, k3s_config=None, encryption_config=None):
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
    return subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True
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


def test_datastore_without_secrets_fails(tmp_path):
    db = _state_db(tmp_path, [(CONFIGMAP, SEALED, None, 0)])
    assert _run(tmp_path, db).returncode == 1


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


def test_runs_after_the_scripts_that_write_secrets():
    # k3s-post-start runs cluster-init scripts in `sort -V` order. On a fresh datastore the
    # check needs a Secret to exist; 03-k3s-validator-auth writes one and is security-critical.
    names = sorted(p.name for p in SCRIPT.parent.glob("*.sh"))
    assert names.index(SCRIPT.name) > names.index("03-k3s-validator-auth.sh")
