"""cri-list-helper: one JSON document with the chute pods, containers, images and each running
chutes container's GPU record.

The script runs as a copy with its k3s path pointing at a stub crictl. The stub answers each
query from fixtures and records the arguments it was called with.
"""

import json

from conftest import REPO

SCRIPT = REPO / "ansible/guest/roles/attestation-service/files/cri-list-helper"

K3S_STUB = r"""#!/usr/bin/env bash
# k3s crictl --config <file> <command> ...
shift 3
echo "$*" >> "$STATE/calls"
case "$1" in
  inspectp) echo '{"status": {"id": "pod-a"}}' ;;
  images) echo '{"images": []}' ;;
  ps)
    if [ "$2" = "--namespace" ]; then printf 'ctr-a\nctr-gone\n'; else echo '{"containers": []}'; fi ;;
  inspect)
    id="${@: -1}"
    [ "$id" = ctr-gone ] && exit 1
    printf '{"id":"%s"\n' "$id"
    printf ',"devices":[{"path":"/dev/nvidia3","major":195,"minor":3}]\n'
    printf ',"cdi":[{"name":"k8s.device-plugin.nvidia.com/gpu=GPU-x"}]\n}' ;;
esac
"""


def _helper(shell):
    k3s = shell.tmp / "k3s"
    k3s.write_text(K3S_STUB)
    k3s.chmod(0o755)
    script = shell.tmp / "cri-list-helper"
    script.write_text(
        SCRIPT.read_text().replace('K3S_BIN="/usr/local/bin/k3s"', f'K3S_BIN="{k3s}"')
    )
    return script


def test_the_document_carries_each_running_chutes_containers_gpu_record(shell):
    script = _helper(shell)

    result = shell.run(str(script), env={"STATE": str(shell.tmp)}, require=("sh",))

    assert result.returncode == 0, result.stderr
    document = json.loads(result.stdout)
    assert document["pods"] == [{"status": {"id": "pod-a"}}]
    # The container that exited between ps and inspect is left out, not a failure.
    assert document["container_devices"] == [
        {
            "id": "ctr-a",
            "devices": [{"path": "/dev/nvidia3", "major": 195, "minor": 3}],
            "cdi": [{"name": "k8s.device-plugin.nvidia.com/gpu=GPU-x"}],
        }
    ]
    calls = (shell.tmp / "calls").read_text()
    assert "ps --namespace ^chutes$ --state running -q" in calls
    # Only the template's fields leave the runtime spec, never the whole inspect output.
    assert "inspect -o go-template --template" in calls
    assert "inspect -o json" not in calls
