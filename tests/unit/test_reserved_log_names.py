"""The admission policy reserves for system workloads the pod names the pods/log authorizer
lets the miner read, so a chute cannot take one of those names.

The two lists live in different files (the authorizer's default setting and the measured
policy); this keeps them equal.
"""

import json
import re
from pathlib import Path

from sek8s.config import AdmissionConfig

POLICY = (
    Path(__file__).resolve().parents[2]
    / "ansible/guest/roles/admission-controller/files/policies/chute_identity.rego"
)


def _policy_prefixes():
    match = re.search(
        r"^chute_reserved_name_prefixes := (\[.*\])$", POLICY.read_text(), re.MULTILINE
    )
    assert match, "chute_reserved_name_prefixes not found in the policy"
    return json.loads(match.group(1))


def test_policy_reserves_exactly_the_names_the_authorizer_allows():
    allowed = AdmissionConfig.model_fields["authz_allowed_log_prefixes"].default

    assert sorted(_policy_prefixes()) == sorted(allowed)
