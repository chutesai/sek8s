### Fixed
- `00-verify-secrets-encrypted.sh` waits for k3s's first secret instead of powering the VM off
  when it runs before one exists. The datastore is new every boot, and the step can start a second
  after the API server answers, when only configmaps have been written. It re-reads the datastore
  every second until a sealed secret row exists, for up to `SECRET_WAIT_SECONDS` (120 s by
  default, inside the step's 300 s timeout). Any unsealed secret or configmap row fails at once,
  and no secret row by the deadline powers the VM off with its own log line.
