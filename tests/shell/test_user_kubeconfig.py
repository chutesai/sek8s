"""k3s-user-kubeconfig.sh, run by 03-k3s-{miner,validator}-kubeconfig.sh: one kubeconfig per user.

Driven with stub kubectl/openssl/curl/ip/hostname. Each run requests a client certificate for
its user and stores the kubeconfig under that user's name: the miner's in `default`, the
validator's in `attestation-system`.
"""

import base64
from pathlib import Path
from types import SimpleNamespace

import pytest

SHARED = "ansible/guest/roles/k3s/files/k3s-user-kubeconfig.sh"
REPO = Path(__file__).resolve().parents[2]
MINER = "ansible/guest/roles/k3s/files/cluster-init/03-k3s-miner-kubeconfig.sh"
VALIDATOR = "ansible/guest/roles/k3s/files/cluster-init/03-k3s-validator-kubeconfig.sh"

# `get <kind> <name>-kubeconfig` fails unless $EXISTING is set (nothing stored yet); `get csr`
# prints an issued certificate; `apply` records the manifest it was given.
KUBECTL_STUB = """
echo "$*" >> "$RECORD"
case "$1 $2" in
  "get secret"|"get configmap") [ -n "${EXISTING:-}" ]; exit $? ;;
  "get csr") printf 'Y2VydA==' ;;
  "config view")
    case "$*" in
      *certificate-authority-data*) printf 'Q0E=' ;;
      *) printf 'https://127.0.0.1:6443' ;;
    esac ;;
  "apply -f") cat >> "$APPLIED"; echo "---" >> "$APPLIED" ;;
esac
exit 0
"""
# `req` copies the request config so the subject can be read back; outputs are placeholders.
OPENSSL_STUB = """
out="" config=""
while [ $# -gt 0 ]; do
  case "$1" in
    -out) out="$2"; shift ;;
    -config) config="$2"; shift ;;
  esac
  shift
done
[ -n "$config" ] && cp "$config" "$CSR_CONFIG"
[ -n "$out" ] && echo placeholder > "$out"
exit 0
"""


@pytest.fixture
def run(shell):
    shell.stub("kubectl", KUBECTL_STUB)
    shell.stub("openssl", OPENSSL_STUB)
    shell.stub("curl", "echo 203.0.113.7\n")
    shell.stub("ip", "echo '    inet 10.0.0.5/24 scope global eth0'\n")
    shell.stub("hostname", "echo node-1\n")
    for name in ("kubectl.log", "applied.yaml", "csr.conf"):
        (shell.tmp / name).write_text("")

    def _run(script, **extra):
        env = {
            "RECORD": str(shell.tmp / "kubectl.log"),
            "APPLIED": str(shell.tmp / "applied.yaml"),
            "CSR_CONFIG": str(shell.tmp / "csr.conf"),
            "LOG_FILE": str(shell.tmp / "log.txt"),
            "USER_KUBECONFIG_SCRIPT": str(REPO / SHARED),
            **extra,
        }
        result = shell.run(script, env=env)
        return SimpleNamespace(
            result=result,
            calls=(shell.tmp / "kubectl.log").read_text().splitlines(),
            applied=(shell.tmp / "applied.yaml").read_text(),
            csr_config=(shell.tmp / "csr.conf").read_text(),
        )

    return _run


def _stored_kubeconfig(applied):
    (line,) = [ln for ln in applied.splitlines() if ln.startswith("  kubeconfig: ")]
    return base64.b64decode(line.split(": ", 1)[1]).decode()


@pytest.mark.parametrize(
    "script, user, namespace",
    [(MINER, "miner", "default"), (VALIDATOR, "validator", "attestation-system")],
)
def test_kubeconfig_is_stored_under_the_user_name(run, script, user, namespace):
    out = run(script)

    assert out.result.returncode == 0, out.result.stdout + out.result.stderr
    assert f"CN = {user}\nO = {user}\n" in out.csr_config
    assert f"  name: {user}-csr\n" in out.applied
    assert f"certificate approve {user}-csr" in out.calls
    assert (
        f"kind: Secret\nmetadata:\n  name: {user}-kubeconfig\n  namespace: {namespace}\n"
        in (out.applied)
    )


@pytest.mark.parametrize("script", [MINER, VALIDATOR])
def test_kubeconfig_holds_the_issued_certificate_and_public_endpoint(run, script):
    kubeconfig = _stored_kubeconfig(run(script).applied)

    assert "server: https://203.0.113.7:6443" in kubeconfig
    assert "certificate-authority-data: Q0E=" in kubeconfig
    assert (
        "client-certificate-data: " + base64.b64encode(b"cert").decode() in kubeconfig
    )
    assert "namespace: default" in kubeconfig


def test_validator_secret_is_not_written_where_the_miner_one_is(run):
    out = run(VALIDATOR)

    assert "namespace: default" not in out.applied
    assert not any(c.startswith("get secret miner-kubeconfig") for c in out.calls)


@pytest.mark.parametrize(
    "script, lookup",
    [
        (MINER, "get secret miner-kubeconfig -n default"),
        (VALIDATOR, "get secret validator-kubeconfig -n attestation-system"),
    ],
)
def test_existing_kubeconfig_is_left_alone(run, script, lookup):
    out = run(script, EXISTING="1")

    assert out.result.returncode == 0, out.result.stderr
    assert lookup in out.calls
    assert out.applied == ""


def test_shared_script_requires_a_user(run):
    out = run(SHARED)

    assert out.result.returncode != 0
    assert "CERT_NAME" in out.result.stderr
    assert out.applied == ""
