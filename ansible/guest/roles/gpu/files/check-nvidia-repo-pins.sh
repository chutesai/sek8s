#!/bin/bash
# check-nvidia-repo-pins.sh: fail unless every installed package NVIDIA's CUDA repository serves is
# at its pinned version.
#
#   check-nvidia-repo-pins.sh <pin file> <nvidia_pkg_version> <container toolkit version> <nvlsm version>
#
# The pin file is the apt preferences file nvidia-repo-pins. Packages it does not name are expected
# at the version given here: nvidia-* and libnvidia-* at nvidia_pkg_version, the container toolkit
# packages at its version, nvlsm at its version. Prints each package that differs.
set -euo pipefail

PIN_FILE="$1"
NVIDIA_PKG_VERSION="$2"
TOOLKIT_VERSION="$3"
NVLSM_VERSION="$4"
LISTS_DIR="/var/lib/apt/lists"
TOOLKIT_PACKAGES="nvidia-container-toolkit nvidia-container-toolkit-base libnvidia-container-tools libnvidia-container1"

repo_packages() {
    local found=0 list
    for list in "$LISTS_DIR"/developer.download.nvidia.com_*_Packages; do
        [ -e "$list" ] || continue
        found=1
        awk '/^Package: /{print $2}' "$list"
    done
    if [ "$found" = 0 ]; then
        echo "no package list for NVIDIA's repository in $LISTS_DIR" >&2
        return 1
    fi
}

repo=$(repo_packages | sort -u)
installed=$(dpkg-query -W -f='${db:Status-Status} ${Package} ${Version}\n' | awk '$1 == "installed" {print $2, $3}')

awk -v nvidia="$NVIDIA_PKG_VERSION" -v toolkit="$TOOLKIT_VERSION" -v nvlsm="$NVLSM_VERSION" \
    -v toolkit_packages="$TOOLKIT_PACKAGES" '
    src == "pins" && /^Package: / { name = $2 }
    src == "pins" && /^Pin: version / { pinned[name] = $3 }
    src == "repo" { in_repo[$1] = 1 }
    src == "installed" && ($1 in in_repo) {
        if ($1 in pinned) want = pinned[$1]
        else if ($1 == "nvlsm") want = nvlsm
        else if (index(" " toolkit_packages " ", " " $1 " ")) want = toolkit
        else if ($1 ~ /^(nvidia|libnvidia)-/) want = nvidia
        else want = "(not pinned)"
        if ($2 != want) { print $1 " " $2 ", expected " want; bad = 1 }
    }
    END { exit bad }
' src=pins "$PIN_FILE" \
    src=repo <(printf '%s\n' "$repo") \
    src=installed <(printf '%s\n' "$installed")
