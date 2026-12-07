#!/bin/bash
# Per-boot values for the Chutes miner GPU chart, printed to stdout as chart values.
# Run by 02-chart-values.sh before the chart install.
#
# Carries the miner credentials, as process-config.py validated them, so the chart creates its
# credentials secret with the real values. 03-k3s-miner-credentials.sh keeps that secret current
# afterwards. k3s-post-start stages the file into 02-chart-values.sh's directory ($STAGED_DIR).
set -euo pipefail

CREDENTIALS_FILE="${CREDENTIALS_FILE:-${STAGED_DIR:-}/miner-credentials.json}"

# JSON is valid YAML. Exactly one of privateKey / seed, as process-config.py writes it.
jq -e '
  if (.ss58 | type) == "string" and ((has("privateKey")) != (has("seed")))
  then {minerCredentials: ({ss58Address: .ss58}
        + if has("privateKey") then {privateKey: .privateKey} else {secretSeed: .seed} end)}
  else error("expected ss58 and exactly one of privateKey / seed")
  end' "$CREDENTIALS_FILE"
