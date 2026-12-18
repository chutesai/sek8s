"""check-nvidia-repo-pins.sh: the guest build fails unless every installed package NVIDIA's CUDA
repository serves is at its pinned version."""

import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "ansible/guest/roles/gpu/files/check-nvidia-repo-pins.sh"
NVIDIA = "595.91.07-1ubuntu1"
TOOLKIT = "1.20.2-1"
NVLSM = "2025.10.12-1"

PINS = """# comment

Package: dkms
Pin: version 1:3.4.5-1ubuntu1
Pin-Priority: 1001

Package: libnvidia-egl-gbm1
Pin: version 1.1.4-2ubuntu1
Pin-Priority: 1001
"""

REPO = [
    "dkms",
    "libnvidia-egl-gbm1",
    "nvidia-dkms-open",
    "libnvidia-compute",
    "nvidia-container-toolkit",
    "nvlsm",
    "cuda-keyring",
]

INSTALLED = {
    "dkms": "1:3.4.5-1ubuntu1",
    "libnvidia-egl-gbm1": "1.1.4-2ubuntu1",
    "nvidia-dkms-open": NVIDIA,
    "libnvidia-compute": NVIDIA,
    "nvidia-container-toolkit": TOOLKIT,
    "nvlsm": NVLSM,
    "bash": "5.2.21-2ubuntu4",
}


@pytest.fixture
def check(shell):
    """Run a copy of the script against a fake apt list and dpkg database."""
    lists = shell.tmp / "lists"
    lists.mkdir()
    script = shell.tmp / "check.sh"
    script.write_text(
        SCRIPT.read_text().replace(
            'LISTS_DIR="/var/lib/apt/lists"', f'LISTS_DIR="{lists}"'
        )
    )
    pins = shell.tmp / "pins"
    pins.write_text(PINS)

    def run(installed=None, repo=REPO, pins_text=PINS, write_list=True):
        pins.write_text(pins_text)
        if write_list:
            (
                lists
                / "developer.download.nvidia.com_compute_cuda_repos_ubuntu2404_x86%5f64_Packages"
            ).write_text("".join(f"Package: {p}\nVersion: x\n\n" for p in repo))
        rows = "".join(
            f"installed {p} {v}\\n" for p, v in (installed or INSTALLED).items()
        )
        shell.stub("dpkg-query", f'printf "{rows}"\n')
        env = dict(os.environ, PATH=f"{shell.bin}{os.pathsep}{os.environ['PATH']}")
        return subprocess.run(
            ["bash", str(script), str(pins), NVIDIA, TOOLKIT, NVLSM],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
        )

    return run


def test_packages_at_their_pinned_versions_pass(check):
    result = check()

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(
    ("package", "version", "expected"),
    [
        ("dkms", "1:3.4.6-1ubuntu1", "1:3.4.5-1ubuntu1"),
        ("libnvidia-egl-gbm1", "1.1.5-1ubuntu1", "1.1.4-2ubuntu1"),
        ("nvidia-dkms-open", "610.43.02-1ubuntu1", NVIDIA),
        ("nvidia-container-toolkit", "1.20.3-1", TOOLKIT),
        ("nvlsm", "2025.11.01-1", NVLSM),
    ],
)
def test_a_package_at_another_version_fails(check, package, version, expected):
    result = check(installed={**INSTALLED, package: version})

    assert result.returncode == 1
    assert result.stdout == f"{package} {version}, expected {expected}\n"


def test_a_repository_package_without_a_pin_fails(check):
    result = check(installed={**INSTALLED, "cuda-keyring": "1.1-1"})

    assert result.returncode == 1
    assert result.stdout == "cuda-keyring 1.1-1, expected (not pinned)\n"


def test_a_package_the_repository_does_not_serve_is_not_checked(check):
    """bash comes from Ubuntu's archive, which the snapshot pins."""
    assert check(installed={**INSTALLED, "bash": "9"}).returncode == 0


def test_no_list_for_the_repository_fails(check):
    result = check(write_list=False)

    assert result.returncode == 1
    assert "no package list for NVIDIA's repository" in result.stderr
