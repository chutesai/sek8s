"""Tests for 02-helm-chart-install.sh: install of the measured charts at boot.

Driven with stub helm/curl/poweroff. With no install marker every chart spec is installed
from its archive in file-name order and the marker is written; with the marker nothing runs.
Every chart is fatal, and an installed chart is left alone by the reconciler on the same boot.
"""

import json
from pathlib import Path

import pytest

INSTALL = "ansible/guest/roles/k3s/files/cluster-init/02-helm-chart-install.sh"
RECONCILE = "ansible/guest/roles/k3s/files/cluster-init/04-helm-chart-upgrade.sh"

STUB_HELM = """
case "$1" in
  list) echo "[{\\"name\\":\\"alpha\\",\\"status\\":\\"deployed\\"}]"; exit 0 ;;
  upgrade)
    echo "$*" >> "$HELM_RECORD"
    for a in "$@"; do
      case "$a" in */generated/*) cp "$a" "$GENERATED_COPY" ;; esac
    done
    case " $* " in *" ${HELM_FAIL_RELEASE:-none} "*) exit 1 ;; esac
    exit 0 ;;
esac
exit 0
"""
STUB_CURL = "exit 0\n"
# Serves the two admission webhook configurations from $WEBHOOK_DIR/<kind>.json; a missing file
# is a configuration the API server does not have.
STUB_KUBECTL = """
f="$WEBHOOK_DIR/$2.json"
[ -f "$f" ] && cat "$f"
"""


def _webhook(name, failure_policy, ca_bundle="Y2EK", url="https://127.0.0.1:8443/x"):
    return {
        "metadata": {"name": name},
        "webhooks": [
            {
                "name": f"{name}.local",
                "clientConfig": {"url": url, "caBundle": ca_bundle},
                "failurePolicy": failure_policy,
            }
        ],
    }


WEBHOOKS = {
    "validatingwebhookconfiguration": _webhook("admission-controller-webhook", "Fail"),
    "mutatingwebhookconfiguration": _webhook("admission-controller-mutator", "Ignore"),
}
STUB_POWEROFF = 'echo "poweroff $*" >> "$POWEROFF_RECORD"\nexit 0\n'

REQUIRE = ("bash", "jq", "sha256sum")


def _conf(charts, name, extra=""):
    """A chart spec named <prefix>-<release>.conf for release <release>."""
    release = name.split("-", 1)[1]
    archive = charts / "archives" / f"{release}-1.0.0.tgz"
    archive.write_bytes(f"archive of {release}".encode())
    (charts / f"{name}.conf").write_text(
        f'RELEASE="{release}"\nNAMESPACE="{release}-ns"\nCHART="{archive}"\nVERSION="1.0.0"\n'
        f"{extra}"
    )
    return archive


def _setup(shell):
    charts = shell.tmp / "charts"
    (charts / "archives").mkdir(parents=True)
    (charts / "values").mkdir()
    markers = shell.tmp / "markers"
    markers.mkdir()
    generated = shell.tmp / "generated"
    generated.mkdir()
    for name in ("helm.txt", "poweroff.txt"):
        (shell.tmp / name).write_text("")
    shell.stub("helm", STUB_HELM)
    shell.stub("curl", STUB_CURL)
    shell.stub("poweroff", STUB_POWEROFF)
    shell.stub("kubectl", STUB_KUBECTL)
    webhooks = shell.tmp / "webhooks"
    webhooks.mkdir()
    for kind, config in WEBHOOKS.items():
        (webhooks / f"{kind}.json").write_text(json.dumps(config))
    env = {
        "CHARTS_DIR": str(charts),
        "MARKER_DIR": str(markers),
        "MARKERS_DIR": str(markers / "charts"),
        "GENERATED_VALUES_DIR": str(generated),
        "LOG_FILE": str(shell.tmp / "log.txt"),
        "INSTALL_RETRY_DELAY": "0",
        "INSTALL_ATTEMPTS": "2",
        "RECONCILE_RETRY_DELAY": "0",
        "HELM_RECORD": str(shell.tmp / "helm.txt"),
        "POWEROFF_RECORD": str(shell.tmp / "poweroff.txt"),
        "WEBHOOK_DIR": str(webhooks),
        "WEBHOOK_WAIT_ATTEMPTS": "2",
        "WEBHOOK_WAIT_DELAY": "0",
        "GENERATED_COPY": str(shell.tmp / "generated-seen.yaml"),
    }
    return charts, markers, generated, env


def _calls(shell):
    return (shell.tmp / "helm.txt").read_text().splitlines()


def _powered_off(shell):
    return (shell.tmp / "poweroff.txt").read_text() != ""


def test_fresh_volume_installs_every_chart_in_file_name_order(shell):
    charts, markers, _, env = _setup(shell)
    # Release names sort the other way; the numeric prefix decides.
    _conf(charts, "30-alpha")
    _conf(charts, "10-gamma")
    _conf(charts, "20-beta")

    result = shell.run(INSTALL, env=env, require=REQUIRE)

    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(shell)
    assert [c.split()[2] for c in calls] == ["gamma", "beta", "alpha"]
    assert all(c.startswith("upgrade --install ") for c in calls)
    assert all("--create-namespace" in c and "--version 1.0.0" in c for c in calls)
    assert (markers / "charts-installed").is_file()
    assert not _powered_off(shell)


def test_install_marker_skips_everything(shell):
    charts, markers, _, env = _setup(shell)
    _conf(charts, "10-alpha")
    (markers / "charts-installed").write_text("earlier run\n")

    result = shell.run(INSTALL, env=env, require=REQUIRE)

    assert result.returncode == 0, result.stderr
    assert _calls(shell) == []


def test_chart_is_installed_from_its_archive_with_values_and_flags(shell):
    charts, _, _, env = _setup(shell)
    archive = _conf(
        charts,
        "10-alpha",
        'EXTRA_FLAGS="--disable-openapi-validation"\n',
    )
    values = charts / "values" / "10-alpha.yaml"
    values.write_text("a: 1\n")

    result = shell.run(INSTALL, env=env, require=REQUIRE)

    assert result.returncode == 0, result.stderr
    (call,) = _calls(shell)
    assert f"upgrade --install alpha {archive} --namespace alpha-ns" in call
    assert f"-f {values}" in call
    assert "--disable-openapi-validation" in call
    assert "--reuse-values" not in call


def test_verify_passes_the_staged_keyring(shell):
    charts, _, _, env = _setup(shell)
    _conf(charts, "10-alpha", 'VERIFY="true"\n')
    staged = shell.tmp / "staged"
    staged.mkdir()
    (staged / "helm-pubkey.gpg").write_text("key")

    result = shell.run(INSTALL, env={**env, "STAGED_DIR": str(staged)}, require=REQUIRE)

    assert result.returncode == 0, result.stderr
    assert f"--verify --keyring {staged}/helm-pubkey.gpg" in _calls(shell)[0]


def test_verify_without_a_keyring_powers_off(shell):
    charts, markers, _, env = _setup(shell)
    _conf(charts, "10-alpha", 'VERIFY="true"\n')

    result = shell.run(
        INSTALL, env={**env, "STAGED_DIR": str(shell.tmp / "absent")}, require=REQUIRE
    )

    assert result.returncode == 1
    assert _calls(shell) == []
    assert _powered_off(shell)
    assert not (markers / "charts-installed").exists()


def test_generated_values_are_passed_to_their_chart_and_removed(shell):
    charts, _, generated, env = _setup(shell)
    _conf(charts, "10-alpha")
    _conf(charts, "20-beta")
    (generated / "20-beta.yaml").write_text("fromBoot: yes\n")

    result = shell.run(INSTALL, env=env, require=REQUIRE)

    assert result.returncode == 0, result.stderr
    alpha, beta = _calls(shell)
    assert str(generated) not in alpha
    assert f"-f {generated}/20-beta.yaml" in beta
    assert (shell.tmp / "generated-seen.yaml").read_text() == "fromBoot: yes\n"
    assert not generated.exists()


def test_chart_with_a_generator_but_no_generated_values_powers_off(shell):
    charts, markers, _, env = _setup(shell)
    _conf(charts, "10-alpha")
    (charts / "values.d").mkdir()
    (charts / "values.d" / "10-alpha.sh").write_text("exit 1\n")

    result = shell.run(INSTALL, env=env, require=REQUIRE)

    assert result.returncode == 1
    assert _calls(shell) == []
    assert _powered_off(shell)
    assert not (markers / "charts-installed").exists()


def test_install_marker_leaves_generated_values_alone(shell):
    charts, markers, generated, env = _setup(shell)
    _conf(charts, "10-alpha")
    (markers / "charts-installed").write_text("earlier run\n")

    result = shell.run(INSTALL, env=env, require=REQUIRE)

    assert result.returncode == 0, result.stderr
    assert generated.exists()


def test_failed_install_powers_off_and_leaves_no_marker(shell):
    charts, markers, _, env = _setup(shell)
    _conf(charts, "10-alpha")
    _conf(charts, "20-beta")

    result = shell.run(
        INSTALL, env={**env, "HELM_FAIL_RELEASE": "beta"}, require=REQUIRE
    )

    assert result.returncode == 1
    assert [c.split()[2] for c in _calls(shell)] == ["alpha", "beta", "beta"]
    assert _powered_off(shell)
    assert not (markers / "charts-installed").exists()


@pytest.mark.parametrize("debug, powers_off", [("true", False), ("false", True)])
def test_failed_install_powers_off_unless_debug(shell, debug, powers_off):
    charts, markers, _, env = _setup(shell)
    _conf(charts, "10-alpha")

    result = shell.run(
        INSTALL,
        env={**env, "HELM_FAIL_RELEASE": "alpha", "K3S_POST_START_DEBUG": debug},
        require=REQUIRE,
    )

    assert result.returncode == 1
    assert _powered_off(shell) is powers_off
    assert not (markers / "charts-installed").exists()


def test_missing_archive_powers_off(shell):
    charts, _, _, env = _setup(shell)
    archive = _conf(charts, "10-alpha")
    archive.unlink()

    result = shell.run(INSTALL, env=env, require=REQUIRE)

    assert result.returncode == 1
    assert _calls(shell) == []
    assert _powered_off(shell)


def test_repo_chart_reference_powers_off(shell):
    charts, _, _, env = _setup(shell)
    _conf(charts, "10-alpha")
    conf = charts / "10-alpha.conf"
    conf.write_text(conf.read_text().replace(str(charts / "archives"), "repo"))

    result = shell.run(INSTALL, env=env, require=REQUIRE)

    assert result.returncode == 1
    assert _calls(shell) == []
    assert _powered_off(shell)


def test_reconciler_skips_a_chart_installed_on_the_same_boot(shell):
    charts, _, _, env = _setup(shell)
    _conf(charts, "10-alpha")
    (charts / "values" / "10-alpha.yaml").write_text("a: 1\n")
    assert shell.run(INSTALL, env=env, require=REQUIRE).returncode == 0
    (shell.tmp / "helm.txt").write_text("")

    result = shell.run(RECONCILE, env=env, require=REQUIRE)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "spec unchanged" in result.stdout
    assert _calls(shell) == []


@pytest.mark.parametrize(
    "kind, config",
    [
        ("validatingwebhookconfiguration", None),
        ("mutatingwebhookconfiguration", None),
        (
            "validatingwebhookconfiguration",
            _webhook("admission-controller-webhook", "Fail", ca_bundle=""),
        ),
        (
            "validatingwebhookconfiguration",
            _webhook("admission-controller-webhook", "Ignore"),
        ),
        (
            "mutatingwebhookconfiguration",
            _webhook(
                "admission-controller-mutator", "Ignore", url="https://10.0.0.1/x"
            ),
        ),
    ],
    ids=[
        "no-validating",
        "no-mutating",
        "no-ca-bundle",
        "validating-ignores",
        "remote-url",
    ],
)
def test_charts_wait_for_registered_webhooks_and_fail_closed(shell, kind, config):
    charts, markers, _, env = _setup(shell)
    _conf(charts, "10-alpha")
    path = Path(env["WEBHOOK_DIR"]) / f"{kind}.json"
    if config is None:
        path.unlink()
    else:
        path.write_text(json.dumps(config))

    result = shell.run(INSTALL, env=env, require=REQUIRE)

    assert result.returncode == 1
    assert _powered_off(shell)
    assert _calls(shell) == []
    assert not (markers / "charts-installed").exists()


def test_charts_fail_closed_when_the_webhook_never_answers(shell):
    charts, _, _, env = _setup(shell)
    _conf(charts, "10-alpha")
    shell.stub("curl", "exit 7\n")

    result = shell.run(INSTALL, env=env, require=REQUIRE)

    assert result.returncode == 1
    assert _powered_off(shell)
    assert _calls(shell) == []
