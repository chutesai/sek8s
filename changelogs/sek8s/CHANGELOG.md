# Changelog

All notable changes to the `sek8s` package will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

Version source of truth: `src/sek8s/VERSION`

> **Note:** Prior to 0.2.5, the sek8s package and VM image shared a single version
> and codebase. Entries below 0.2.5 reflect service-level changes from that era.

## [0.6.1] - 2026-12-23

### Added
- The system-manager status API lists `cri-list`. Its logs include the per-connection helper runs, which report why the container runtime view could not be read (shown by admission as "Container runtime data is not JSON").
- Service logs from the system-manager status API can be paged back: a response that stops short of older entries carries `older_cursor`, and passing it as `before` returns the entries before it.

### Changed
- "Container runtime data is not JSON" now gives the byte count and how the data starts; 0 bytes means the cri-list helper failed before writing anything.

### Fixed
- Service logs from the system-manager status API return the number of lines asked for (up to 1000). They were cut to the last 16 KiB, about 50 lines of k3s, starting part-way through a line.

## [0.6.0] - 2026-12-17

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

## [0.5.0] - 2026-10-10

### Added
- AMD SEV-SNP attestation. The attestation service picks its evidence provider at runtime from
  `/dev/tdx_guest` or `/dev/sev-guest`. `SnpQuoteProvider` reads the PSP-signed report through
  configfs-TSM, falling back to the `SNP_GET_REPORT` ioctl. Both platforms bind
  `nonce || sha256(server cert public key)` into the report data.
- `GET /quote` on the attestation service, an alias of `/tdx/quote` (kept) that returns the TDX
  quote or the SEV-SNP report.
- system-manager signs validator requests with `MINER_PRIVATE_KEY` (the 64-byte sr25519 private
  key) when set, else `MINER_SEED`, through the shared `sek8s_common.hotkey.load_miner_keypair`
  (also used by the attestation proxy). Errors never contain key material.

### Changed
- system-manager refuses to sign with a key whose address is not `MINER_SS58`, instead of signing
  as another hotkey, and `MinerConfig.miner_keypair` returns None when no key is set.
- `AttestationResponse` carries the evidence in `quote` on every platform (a TDX quote or the
  raw SEV-SNP report), the field the API reads; it tells the platforms apart by the bytes.
  `tdx_quote` is gone: the API reads it only as a fallback for older VMs, so this release needs
  an API that reads `quote`.

### Fixed
- Quote nonce validation (`sek8s.nonce`) requires exactly 64 hex characters. It used
  `bytes.fromhex`, which skips whitespace between byte pairs, so a 64-character nonce with a
  gap decoded short of 32 bytes (refused downstream regardless).

## [0.4.0] - 2026-09-14

### Added
- `WebServer.serve()` (async) in `sek8s-common`, alongside `run()` (blocking).
  Both derive their uvicorn arguments from a single `_uvicorn_kwargs()` source of
  truth, so every server honours its full TLS/mTLS/bind config regardless of how
  it is hosted (single-server process via `run()`, or several servers sharing one
  event loop via `serve()`).
- **Chute log shipper agent (`sek8s.log_shipper`, Phase 1).** New headless asyncio package
  (`config`, `crictl`, `checkpoint`, `shipper`, `agent`, `exceptions`) with a `chute-log-shipper`
  console entry, closing the gap where a chute crashing before instance registration left its logs
  unreachable. No new dependencies (reuses `aiohttp` + the `run_command` shell pattern; no k8s API
  access). It discovers chute pods via the CRI socket (`k3s crictl pods -o json`, through a
  restricted wrapper), reads their logs off `/var/log/pods`, and streams them to the validator over
  the per-boot CVM mTLS leaf.
  - **Streaming read path (deterministic memory).** A single coroutine per pod tails only *new*
    bytes from a bounded `buffer_bytes` window (byte offset per log file keyed by inode, so it
    follows kubelet rotation; reset on truncation), rather than re-reading whole files. Memory is
    bounded to `buffer_bytes × pods` (≤ 1 chute pod per GPU); a slow validator pauses reading
    (backpressure); only complete logical lines are shipped (window-cut lines and CRI `P`-runs are
    held); the shipped offset is committed on success and persisted to a `{config_id → {inode →
    offset}}` checkpoint for restart resume. No wall-clock backstop — termination is the validator's
    job (`204`).
  - **Only the `chute` container is captured** (`CONTAINER_NAME`; admission-enforced name);
    init/sidecar containers are skipped so the stream stays single-container and monotonic in `ts`,
    which the validator's high-watermark dedupe relies on.
  - **Wire contract:** `POST https://cvm.chutes.ai/instances/launch_config/{config_id}/logs` with a
    body of `{"deployment_id": "<uuid>", "logs": [{ts, stream, log}]}`. Nothing security-relevant is
    self-asserted — identity is derived validator-side from the mTLS leaf + path + proxy;
    `deployment_id` (from the `chutes/deployment-id` pod label) is the sole top-level field. `204` =
    validator terminated (stop); other 2xx = keep sending; `403`/`404` = rejected (stop + log the
    reason); `413` = payload too large → split the batch and retry the halves (and shrink the batch
    ceiling); any other non-2xx / connection error = transient retry with backoff. No `seq` is sent.
- System status `/services` allowlist now covers `chute-log-shipper` and `opa`. The prod VM has no console
  or SSH access, so an unlisted unit cannot be status-checked or log-tailed by the miner CLI at all.

### Changed
- Split cosign signature verification into two keys: `chutes.pub` for the private localregistry (and wildcard fallback), `dockerhub.pub` for Docker Hub `parachutes/*` images
- `AdmissionConfig`: replaced `chutes_cosign_public_key_path` (`CHUTES_COSIGN_PUBLIC_KEY_PATH`) with `chutes_public_key_path` (`CHUTES_PUBLIC_KEY_PATH`) and new `dockerhub_public_key_path` (`DOCKERHUB_PUBLIC_KEY_PATH`)
- `ValidationContext.required_key_path: Optional[Path]` replaced by `required_key_paths: set[Path]`; `_require_ctx_key` now validates against set membership rather than a single path
- `AdmissionConfig.authz_allowed_log_prefixes` default updated: `"registry-"` replaced with `"chutes-registry-"` to match the new Helm chart Service/Deployment name (`chutes-registry`) introduced in `chutes-miner-gpu` v0.3.0. The old prefix would silently deny miner log access to the registry pod after the chart upgrade.
- `AdmissionConfig.chutes_cosign_public_key_path` (single key) replaced with two separate fields: `chutes_public_key_path` (env `CHUTES_PUBLIC_KEY_PATH`, default `/etc/admission-controller/cosign/chutes.pub`) for localregistry-signed images, and `dockerhub_public_key_path` (env `DOCKERHUB_PUBLIC_KEY_PATH`, default `/etc/admission-controller/cosign/dockerhub.pub`) for Docker Hub-signed images.
- `ValidationContext.required_key_path: Optional[Path]` replaced with `required_key_paths: Set[Path]` — the chutes namespace now accepts images signed by either the localregistry key or the Docker Hub key, eliminating false rejections when images are dual-signed or sourced from different registries.
- `ImageConfig.image_pull_allowed_registries` default changed from `["localhost:30500", "127.0.0.1:30500"]` to `["localregistry.chutes.ai:30500"]` to match the static registry hostname decoupled from the validator hotkey.
- `resolve_to_full_ref` registry-matching predicate updated from `.localregistry.chutes.ai` (dot-prefix, validator-scoped) to `localregistry.chutes.ai` (bare hostname) to reflect the static registry change.
- `AdmissionConfig.chutes_public_key_path` default updated from `/etc/admission-controller/cosign/chutes.pub` to `/run/chutes/signing-keys/cosign/chutes.pub`.
- `AdmissionConfig.dockerhub_public_key_path` default updated from `/etc/admission-controller/cosign/dockerhub.pub` to `/run/chutes/signing-keys/cosign/dockerhub.pub`.
- Registry defaults moved from `localregistry.chutes.ai:30500` to
  `registry.chutes.ai`: `ImageConfig.image_pull_allowed_registries`,
  `AdmissionConfig.allowed_registries`, and the `chutes_public_key_path`
  description in `config.py`.
- `resolve_to_full_ref` (`system_manager/images/util.py`) resolves short-form
  image refs against `registry.chutes.ai` and drops the now-unused
  `localhost` / `127.0.0.1` special-casing for full-ref detection.
- `AdmissionConfig` cosign key documentation updated to reflect that the
  dynamically-fetched cosign keys are now RSA-verified (not PGP-verified)
  against the attested root key before being written to tmpfs. Key paths and
  behavior are unchanged.
- Guest services now install a loguru sink with `diagnose=False`
  (`sek8s_common.log_config.configure_logging`, called from each service entrypoint). Loguru's default
  renders frame-local *values* into exception tracebacks, which on an error path could write request data
  into a journal the miner can read over the status API. Tracebacks are otherwise unchanged — `backtrace`
  stays on, so every frame, line, and source line is still logged.
- Rebuilt the chute log shipper around three parts with one job each: an agent that watches
  for pods, a shipper per pod that ships until the validator says stop, and a reader that
  turns log files into batches. Reading and shipping were previously interleaved in one
  class, which is how two defects hid in it.
- **Config**: `BUFFER_BYTES` is retired. `BATCH_MAX_BYTES` now bounds both the batch and the
  per-pod memory ceiling, because only one batch is held at a time. Existing images are
  unaffected — unknown settings are ignored — but the setting no longer does anything.
- `run_command` now fails closed: a non-zero exit raises `500 command_failed` carrying the
  command, exit code and first line of stderr. Callers where a non-zero exit is meaningful
  opt out with `check=False` and say why — `systemctl show` (a reportable service state
  that the overview renders as degraded), `df` (a supplementary field that degrades to
  null), `nvidia-smi` (reported rather than consumed, with `status`/`exit_code` in the
  body), and `du` (which exits 1 for any unreadable subtree while still reporting the
  rest, so it is gated on having produced output at all).
- Cache size accounting dropped partial downloads. `scan_cache_dir` counts only blobs that
  already have a snapshot symlink — which HuggingFace creates when a file finishes — so
  `.incomplete` blobs were invisible to it, and `du` was consulted only while a download was
  actively running. A cancelled or crashed download therefore reported megabytes while holding
  tens of gigabytes (measured: 18 MB reported against 14.9 GiB on disk), and `cleanup()`'s
  max-size eviction cannot reclaim space it cannot see. Every state except `PRESENT` — the one
  state with no partials, since the complete marker is written last — is now sized with `du`.

### Fixed
- The TDX quote provider now validates the supplied nonce (exactly 64 hex characters) and asserts
  the assembled REPORTDATA is exactly 128 hex characters, instead of truncating it. A malformed
  nonce is rejected with HTTP 400 rather than producing a quote.
- Status endpoints answered `200 OK` with empty results when the subprocess behind them
  failed, making a broken privileged path indistinguishable from a healthy-but-empty VM:
  `/status/disk/space` reported `total_size_bytes: 0` when `du` never ran, and
  `/status/services/{id}/logs` reported zero entries when `journalctl` failed.

### Removed
- system-manager's `ImageManager` no longer pulls images. Removed the cosign-verified pull
  path (`start_pull` / pull-status tracking, `PullStatusEnum` / `PullSnapshot`), the
  `COSIGN_PUBLIC_KEY_PATH` (`cosign_public_key_path`) setting, and the `CosignClient`
  dependency. It now only lists, deletes, and prunes containerd images; image signature
  verification stays with the admission controller.

## [0.3.1] - 2026-06-20

### Added
- Retry logic in `download.py` for transient 403 errors caused by presigned CDN URL expiration on large model downloads (up to 5 retries with exponential backoff)
- Presigned-URL credential redaction in model-download error logs (`_redact_urls`): URL query strings (e.g. `?X-Amz-Signature=…`) are replaced with `?<redacted>` before exception text is written to stderr/the journal, so short-lived CDN credentials never get logged.

### Changed
- Upgraded `huggingface_hub` from 0.36.2 to ^1.18.0; removed deprecated `hf-transfer` dependency
- System manager downloads now use throttled XET (`HF_XET_FIXED_DOWNLOAD_CONCURRENCY=16`, `TOKIO_WORKER_THREADS=8`) instead of disabled XET with httpx fallback — benchmarked at ~500 MB/s vs ~22 MB/s in TDX
- Model-download retry classifier now keys on typed exceptions instead of substring matching. Replaced the old `"403"/"Forbidden" in str(exc)` check in `download.py` with `_is_transient_download_error`, which retries only genuine transient download-layer failures (CDN presigned-URL expiry → HTTP 403 on the file GET, and XET transport hiccups) and immediately raises hard auth/availability errors (gated repo, bad/expired token → 401, missing repo/revision → 404, XET auth). This avoids burning 5 retries (~150s) on a permanent failure and avoids treating any message that merely contains "403" as transient.
- Removed internal audit finding-ID references (`SEK8S-NNN`) from public-bound source comments/docstrings; the finding↔test mapping now lives only in the sensitive audit doc, enforced by a new leak-guard test.
- System-manager cache delete now routes its privileged remove through the path-restricted `/usr/local/bin/cache-rm` wrapper instead of `sudo rm`, and `HuggingFaceSnapshot.delete()` gained an in-code guard that refuses any target that isn't a direct child of the HF cache base (defense in depth alongside the wrapper and the router's UUID validation).

### Fixed
- System-manager cache delete (`DELETE /cache/{chute_id}`) returned HTTP 500 when a chute pod had downloaded model files directly into the shared cache: the partial blobs are owned by the pod (uid 1000) and not group-writable, so `shutil.rmtree` fails to unlink them. The privileged-remove fallback in `HuggingFaceSnapshot.delete()` only triggered on `EPERM` (errno 1), but the real failure is `EACCES` (errno 13); both are now handled.
- Re-downloading a chute over a pod-owned partial failed mid-way with `PermissionError [Errno 13]` because the download subprocess cannot write a tmp blob into a pod-owned, non-group-writable directory (and cannot resume it). `start_download` now detects a tree containing entries owned by another process (`_has_foreign_entries`) and, **only when `force=true`**, clears it first. Without `force` the cache download endpoint returns HTTP 409 instead of silently discarding the partial — an INCOMPLETE pod-owned tree is indistinguishable from one a chute pod is still actively downloading.

## [0.3.0] - 2026-05-15

### Added
- `POST /cache/{chute_id}/cancel` endpoint to cancel an in-progress HuggingFace model download, with an optional `cleanup` query parameter to delete partial files from disk after cancelling.
- `POST /cache/purge` endpoint to purge stale HuggingFace revisions from all tracked chutes without evicting any chutes. Returns `purged_bytes` freed. Useful for reclaiming orphaned blobs on a schedule independently from age/size-based cleanup.
- Stale HF revision purging during cache cleanup: after removing chutes that exceed age/size limits, surviving chutes have orphaned revisions pruned via the HuggingFace `delete_revisions` API. Bytes freed by purging are reported separately as `purged_bytes` in the cleanup response.
- `DownloadProcess` class (`cache/download.py`) isolates each model download in a subprocess (`-m sek8s.system_manager.cache.download`), providing clean state properties (`is_running`, `is_done`, `succeeded`, `was_cancelled`, `error`) and SIGTERM-based cancellation without leaking asyncio tasks into the manager.
- `chmod_tree` utility for recursively setting permissions on a cache directory tree (used by the download subprocess pipeline).

### Changed
- `HuggingFaceSnapshot` download state is now tracked via `DownloadProcess` instead of a raw `asyncio.Task`, decoupling download lifecycle management from the manager.
- `CacheCleanupResponse` now includes a `purged_bytes` field alongside `freed_bytes` and `removed_chutes`.
- `CACHE_COMPLETE_MARKER`, `CACHE_STALE_MARKER`, and `chmod_if_owned` moved from `manager.py` to `util.py` to support the subprocess entry point without circular imports.

### Fixed
- Mutating webhook no longer applies `automountServiceAccountToken: false` on Pod UPDATE operations, preventing the API server from rejecting immutable-field mutations (e.g. Job controller finalizer sync on completed CronJob pods).
- OPA validating policy (`chutes.rego`) no longer enforces pod-spec rules on Pod UPDATE operations; pod specs are immutable after creation, so spec checks on UPDATE blocked finalizer removal and pod cleanup for pods created before the SA token policy was deployed.

### Removed
- **Image pull endpoints**: Removed `POST /images/pull` and `GET /images/pull/status`
  from the system manager images API. These endpoints are no longer part of the
  supported image management interface.

## [0.2.6] - 2026-04-07

### Changed
- Refactored sek8s module to contain only necessary code for guest services.

## [0.2.5] - 2026-04-02

### Changed
- Initial release under `src/sek8s/` layout (monorepo package refactor).
- Shared code extracted to `sek8s-common`; `sek8s` depends on `sek8s-common`.

## [0.2.3] - 2026-03-11

### Added
- Image management API in system manager: pull, list, delete, prune images from
  the validator mirror.

### Fixed
- Attestation-proxy restart bug in the attestation-system namespace (now handled
  via kubectl without requiring VM restart).

## [0.2.2] - 2026-03-06

### Changed
- System manager API updated: improved cache download performance, concurrent
  download resource handling.
- Cache cleaner updated to check GPU processes and VRAM threshold before eviction.

### Fixed
- Fixed 500 errors from resource constraints during concurrent model downloads.
