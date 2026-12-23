"""cri-list-helper: one JSON document with the chute pods, containers, images and each running
chutes container's device nodes and device cgroup rules, from its OCI bundle.

The script runs as a copy with its k3s path pointing at a stub crictl and its bundle directory
at fixtures. The stub answers each query from fixtures and records the arguments it was called
with.
"""

import json
import shutil

import pytest
from conftest import REPO

SCRIPT = REPO / "ansible/guest/roles/attestation-service/files/cri-list-helper"
CTR_A = "a257fcdfe6361e03f687c307044340373da28580948dc9166f014b5ddef37d91"
CTR_GONE = "b895954b5c77c786641d61f41d2d67c56431e6d26334a4687eae3157530f5160"

K3S_STUB = r"""#!/usr/bin/env bash
# k3s crictl <command> ...
shift 1
echo "$*" >> "$STATE/calls"
echo "$CRI_CONFIG_FILE $GOMAXPROCS" > "$STATE/env"
if [ "$*" = "${FAIL_ON:-}" ]; then echo "crictl: connection refused" >&2; exit 1; fi
case "$1" in
  inspectp) echo '{"status": {"id": "pod-a"}}' ;;
  images) echo '{"images": []}' ;;
  ps)
    case "$2" in
      --namespace) printf '%s\n' $IDS ;;
      --id) case " $RUNNING " in *" $3 "*) echo "$3" ;; esac ;;
      *) echo '{"containers": []}' ;;
    esac ;;
esac
"""

NODES = [
    {"path": "/dev/nvidia5", "type": "c", "major": 195, "minor": 5, "fileMode": 438},
    {
        "path": "/dev/nvidiactl",
        "type": "c",
        "major": 195,
        "minor": 255,
        "fileMode": 438,
    },
]
RULES = [
    {"allow": False, "access": "rwm"},
    {"allow": True, "type": "c", "major": 195, "minor": 5, "access": "rwm"},
]


@pytest.fixture
def helper(shell):
    if not shutil.which("jq"):
        pytest.skip("required tool not available: jq")
    k3s = shell.tmp / "k3s"
    k3s.write_text(K3S_STUB)
    k3s.chmod(0o755)
    bundles = shell.tmp / "bundles"
    (bundles / CTR_A).mkdir(parents=True)
    (bundles / CTR_A / "config.json").write_text(
        json.dumps(
            {
                "process": {"env": ["CHUTES_SECRET=hunter2"]},
                "linux": {"devices": NODES, "resources": {"devices": RULES}},
            }
        )
    )
    script = shell.tmp / "cri-list-helper"
    script.write_text(
        SCRIPT.read_text()
        .replace('K3S_BIN="/usr/local/bin/k3s"', f'K3S_BIN="{k3s}"')
        .replace(
            'BUNDLES="/run/k3s/containerd/io.containerd.runtime.v2.task/k8s.io"',
            f'BUNDLES="{bundles}"',
        )
        .replace('JQ_BIN="/usr/bin/jq"', f'JQ_BIN="{shutil.which("jq")}"')
    )

    def run(ids, running=(), fail_on=""):
        return shell.run(
            str(script),
            env={
                "STATE": str(shell.tmp),
                "IDS": " ".join(ids),
                "RUNNING": " ".join(running),
                "FAIL_ON": fail_on,
            },
            require=("sh",),
        )

    return run


def test_the_document_carries_each_running_chutes_containers_device_record(
    helper, shell
):
    result = helper([CTR_A, CTR_GONE])

    assert result.returncode == 0, result.stderr
    document = json.loads(result.stdout)
    assert document["pods"] == [{"status": {"id": "pod-a"}}]
    # The container whose bundle is gone (it exited after ps) is left out, not a failure.
    assert document["container_devices"] == [
        {
            "id": CTR_A,
            "devices": [
                {k: n[k] for k in ("path", "type", "major", "minor")} for n in NODES
            ],
            "cgroup": [
                {k: r.get(k) for k in ("allow", "type", "major", "minor", "access")}
                for r in RULES
            ],
        }
    ]
    # Only the device fields leave the bundle, never its environment.
    assert "hunter2" not in result.stdout
    assert (
        "ps --namespace ^chutes$ --state running -q"
        in (shell.tmp / "calls").read_text()
    )


def test_a_container_id_that_is_not_hex_is_refused(helper):
    result = helper([CTR_A, "../" + CTR_A])

    assert result.returncode == 1
    assert "unexpected container id" in result.stderr
    assert result.stdout == ""


def test_a_running_container_whose_bundle_cannot_be_read_fails_the_run(helper, shell):
    result = helper([CTR_A, CTR_GONE], running=[CTR_GONE])

    assert result.returncode == 1
    assert f"unreadable device record for running container {CTR_GONE}" in result.stderr
    assert result.stdout == ""
    assert f"ps --id {CTR_GONE} --state running -q" in (shell.tmp / "calls").read_text()


def test_a_running_container_with_an_empty_bundle_fails_the_run(helper, shell):
    """jq prints nothing for an empty file; without -e the record would be dropped silently."""
    (shell.tmp / "bundles" / CTR_GONE).mkdir()
    (shell.tmp / "bundles" / CTR_GONE / "config.json").write_text("")

    result = helper([CTR_A, CTR_GONE], running=[CTR_GONE])

    assert result.returncode == 1
    assert f"unreadable device record for running container {CTR_GONE}" in result.stderr
    assert result.stdout == ""


def test_crictl_runs_with_the_readable_config_and_few_threads(helper, shell):
    """At a few hundred vCPUs Go's default thread count outgrows the unit's TasksMax."""
    result = helper([CTR_A])

    assert result.returncode == 0, result.stderr
    assert (shell.tmp / "env").read_text().split() == ["/etc/cri-list/crictl.yaml", "4"]


def test_a_failed_crictl_call_logs_crictls_own_error(helper):
    result = helper([CTR_A], fail_on="ps --state running -o json")

    assert result.returncode == 1
    assert "crictl: connection refused" in result.stderr
    assert "error: crictl ps (running containers) failed" in result.stderr
    assert result.stdout == ""
