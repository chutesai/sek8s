"""03-launch-token-writer.sh grants the admission controller only Secret creation in chutes and
writes a fresh token for it, with the cluster CA, readable by the admission group.

Driven with stub kubectl/chown/install that record their calls; the credential directory is the
shipped script's hardcoded path, rewritten in a copy so a run never touches /run.
"""

import base64
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "ansible/guest/roles/k3s/files/cluster-init/03-launch-token-writer.sh"

KUBECTL_STUB = """
echo "$*" >> "$RECORD"
case "$1" in
  apply) cat >> "$MANIFESTS" ;;
  create)
    if [ -s "$TOKEN_FAILURES" ]; then sed -i '1d' "$TOKEN_FAILURES"; exit 1; fi
    printf 'minted-token' ;;
  config) printf '%s' "$CA_B64" ;;
esac
"""


@pytest.fixture
def run_step(shell):
    shell.stub("kubectl", KUBECTL_STUB)
    shell.stub("chown", 'echo "chown $*" >> "$RECORD"')
    shell.stub("install", 'echo "install $*" >> "$RECORD"; mkdir -p "${@: -1}"')
    shell.stub("sleep", "true")
    creds = shell.tmp / "admission-k8s"
    script = shell.tmp / "03-launch-token-writer.sh"
    text = SCRIPT.read_text()
    assert 'CRED_DIR="/run/admission-k8s"' in text
    script.write_text(
        text.replace('CRED_DIR="/run/admission-k8s"', f'CRED_DIR="{creds}"')
    )
    record = shell.tmp / "calls.log"
    manifests = shell.tmp / "manifests.yaml"
    failures = shell.tmp / "token-failures"

    def _run(token_failures=0):
        failures.write_text("fail\n" * token_failures)
        result = shell.run(
            str(script),
            env={
                "LOG_FILE": str(shell.tmp / "step.log"),
                "RECORD": str(record),
                "MANIFESTS": str(manifests),
                "TOKEN_FAILURES": str(failures),
                "CA_B64": base64.b64encode(b"cluster-ca").decode(),
            },
        )
        calls = record.read_text().splitlines() if record.exists() else []
        return result, calls, manifests.read_text() if manifests.exists() else ""

    return _run


def test_writes_the_token_and_ca_for_the_admission_group(run_step, shell):
    result, calls, _ = run_step()

    assert result.returncode == 0, result.stderr
    creds = shell.tmp / "admission-k8s"
    assert (creds / "token").read_text() == "minted-token"
    assert (creds / "ca.crt").read_text() == "cluster-ca"
    assert (creds / "token").stat().st_mode & 0o777 == 0o440
    assert f"install -d -m 0750 -o root -g admission {creds}" in calls
    assert f"chown root:admission {creds}/token.new" in calls
    assert not list(creds.glob("*.new"))


def test_the_service_account_may_only_create_secrets_in_chutes(run_step):
    _, calls, manifests = run_step()

    assert "kind: ServiceAccount" in manifests and "namespace: kube-system" in manifests
    rules = manifests.split("rules:")[1].split("---")[0]
    assert 'resources: ["secrets"]' in rules and 'verbs: ["create"]' in rules
    assert "create token launch-token-writer -n kube-system --duration=8760h" in calls


def test_a_transient_api_failure_is_retried(run_step, shell):
    result, calls, _ = run_step(token_failures=2)

    assert result.returncode == 0, result.stderr
    assert (shell.tmp / "admission-k8s" / "token").read_text() == "minted-token"
    assert sum(c.startswith("create token") for c in calls) == 3


def test_a_token_that_cannot_be_minted_fails_the_step(run_step, shell):
    result, _, _ = run_step(token_failures=20)

    assert result.returncode != 0
    assert not (shell.tmp / "admission-k8s" / "token").exists()
