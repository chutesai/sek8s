### Added
- The admission controller pins each image to its verified digest at pod creation. On a Pod
  `CREATE`, the mutating webhook runs cosign for every tag-only image (containers and init
  containers) whose registry requires a signature and rewrites it to `name@sha256:<digest>`,
  the digest cosign verified, keeping the name as written. This is a prerequisite for workload
  attestation: the digest that is attested is the one containerd runs.
- `COSIGN_POD_PIN_TTL` (default 60 s): how long a verified tag → digest mapping is reused, and
  so the longest a newly pushed tag takes to be picked up by new pods.
- `COSIGN_VERIFY_TIMEOUT` (default 25 s, must be below 30): the limit for one cosign run.

### Changed
- The validating webhook requires a digest reference for every image in a Pod whose registry
  requires a signature. Images an `UPDATE` leaves unchanged are not affected. The rejection
  message says why the image was not pinned: cosign's own error, an unreachable registry, a
  cosign run that is still in progress, or that no pin attempt was recorded for it.
- Controller templates (Deployment, StatefulSet, DaemonSet, Job, CronJob) are no longer
  rewritten; they keep their tags, and each pod they create is pinned to the tag's digest at
  that moment.
- `pin_digest_whitelist` in `cosign-registries.json` now sets a per-image TTL override. Pinning
  applies to every image, listed or not.
- cosign runs are limited to `COSIGN_VERIFY_TIMEOUT` instead of 60 s, so they finish inside the
  30 s Kubernetes allows a webhook call, and a cosign process that reaches the limit is stopped.
  Concurrent admissions of one image share a single cosign run, and validating a controller
  template reuses a digest verified within its TTL instead of running cosign again.
- The authorization webhook denies `pods/log` in the `chutes` namespace, which holds only chute
  workloads, to every user outside `system:masters`, and has no opinion on other requests. It
  replaces the per-pod-name allowlist for the miner user.
- A cosign run that talks only to `registry.chutes.ai` always uses the Chutes roots path as its
  trust store, so it trusts nothing if the file is missing instead of the system store. The
  registry is matched case-insensitively and with or without `:443`.
- The mutating webhook sets the pod-level seccomp profile of a new Pod in the `chutes` namespace
  to `Localhost` `user-workload.json` (`CHUTES_SECCOMP_PROFILE`).
- sek8s-common servers take the client address from the connection only (`proxy_headers=False`
  for uvicorn).
- The admission controller does not start when `cosign-registries.json` exists but cannot be
  read or is not a list or an object with `registries`. A missing file keeps the
  require-signature default.

### Removed
- `AUTHZ_ALLOWED_LOG_PREFIXES` (`authz_allowed_log_prefixes`).
- The mutating webhook's `automountServiceAccountToken` exemption for the agent in the `chutes`
  namespace; the agent runs in `chutes-system`.
