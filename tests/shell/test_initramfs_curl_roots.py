"""Every curl in the initramfs trusts the Chutes roots file and nothing else.

curl trusts its compiled-in CA directory in addition to --cacert unless --capath is given, so
each call that passes --cacert must also pass --capath. Calls are read from the scripts with
line continuations joined.
"""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INITRAMFS_DIRS = [
    REPO / "ansible/guest/roles/prepare-boot-image/files/initramfs",
    REPO / "ansible/guest/roles/signing-keys/files/initramfs",
]


def _curl_calls():
    calls = []
    for directory in INITRAMFS_DIRS:
        for script in sorted(directory.iterdir()):
            text = script.read_text(errors="ignore").replace("\\\n", " ")
            for line in text.splitlines():
                if line.lstrip().startswith("#"):
                    continue
                for match in re.finditer(r"\bcurl\s+-.*", line):
                    calls.append((script.name, match.group(0)))
    return calls


def test_every_curl_with_a_ca_file_also_sets_the_ca_directory():
    calls = [(name, call) for name, call in _curl_calls() if "--cacert" in call]

    assert len(calls) >= 6
    missing = [name for name, call in calls if "--capath" not in call]
    assert not missing, f"curl calls without --capath: {missing}"


def test_every_curl_reaches_the_network_only_with_the_roots_file():
    https = [(n, c) for n, c in _curl_calls() if "--cacert" not in c and "http" in c]

    assert not https, f"curl calls without --cacert: {[n for n, _ in https]}"
