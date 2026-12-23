# Changelog

All notable changes to the VM / guest image will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

Version source of truth: `ansible/guest/VERSION`

## [1.6.2] - 2026-12-23

### Added
- `cri-list` logs are available through the system-manager status API (`/status/services/cri-list/logs`), so a failed container runtime read at chute pod admission can be diagnosed without shell access.
- Service logs from the system-manager status API can be paged back: a response that stops short of older entries carries `older_cursor`, and passing it as `before` returns the entries before it.

### Changed
- A verified `parachutes/cache-cleaner` tag is reused for an hour instead of 60 seconds before it is checked against Docker Hub again, as `failed-chute-cleanup` already was. Every chute pod carries this image, so a node whose pods kept failing admission used up Docker Hub's anonymous pull limit, and from then on every chute pod was refused at signature verification.
- "Container runtime data is not JSON" now gives the byte count and how the data starts; 0 bytes means the cri-list helper failed (see the `cri-list` logs).
- The `cri-list` logs include crictl's own error when the helper fails, and say which call failed.

### Fixed
- kube-apiserver can register the local APIServices it serves itself (CRD groups such as `nvidia.com` and `nfd.k8s-sigs.io`). They were refused and retried continuously, filling the k3s log. APIServices that point at a Service stay blocked.
- Service logs from the system-manager status API return the number of lines asked for (up to 1000). They were cut to the last 16 KiB, about 50 lines of k3s, starting part-way through a line.
- Chute pods are admitted on guests with more than about 230 vCPUs, such as the 252-vCPU B300 classes. There, crictl started more threads than the cri-list helper is allowed and aborted, so every chute pod was refused with "Container runtime data is not JSON". crictl and cosign now run with a fixed `GOMAXPROCS`.

## [1.6.1] - 2026-12-21

### Changed
- Updated the pinned checksum of Intel's SGX repository key file, which Intel republished on 2026-12-18 with a second signing key added.

### Fixed
- Boot no longer intermittently powers off at the secrets encryption check. The check now runs after the cluster-init scripts that write Secrets, so a fresh datastore always has Secret rows to verify.

## [1.6.0] - 2026-12-17

### Added
- `ansible/guest/runtime-images/<guest version>.txt` lists the upstream images that guest version
  pulls at runtime as `<registry>/<repository>:<tag>@<digest>`, one file per supported version.
  `guest-tools/scripts/sign-runtime-images.sh` signs the recorded digests into a separate
  signature repository, and signs nothing when a tag no longer resolves to its recorded digest;
  the images are not copied.
- `guest-tools/scripts/revoke-runtime-image-signatures.sh` lists the signature repository in
  Artifact Registry (`SIGNATURE_REPOSITORY`) and deletes every signature whose image digest is in no version
  list, then fails if any of those digests still has a signature served. It prints the plan and
  removes nothing unless `APPLY=1` is set.
- Cosign registry config accepts `signature_repository`. When set, the admission controller
  looks up that registry's signatures there (cosign's `COSIGN_REPOSITORY`); the image is still
  resolved and pulled from its own registry.
- A `validator` cluster user. New cluster-init step `03-k3s-validator-kubeconfig.sh` mints its
  client certificate and kubeconfig on every boot, the same way as the miner user's, and stores
  it as `attestation-system/validator-kubeconfig`. The attestation proxy mounts that Secret and
  serves it on its external port (`GET /kubeconfig`) to the VM's allowed validator key. The
  validator user is bound to the miner user's roles, in the Chutes chart and in the proxy
  manifest, without Secret access.
- Workload attestation. Every `/attest` quote binds the evidence returned with it: the first
  32 bytes of the report data are `sha256(nonce ‖ [digest ‖ sha256(chute_id) ‖
  sha256(config_id) ‖] sha256(gpu_evidence) ‖ sha256(nvswitch_evidence))` over raw bytes, where `nonce` is the caller's 32-byte value and
  the hashes are over the exact evidence strings in the response. The evidence is collected
  before the quote; the GPU evidence nonce is still the caller's.
  - For a request the attestation proxy's internal port marks with the pod address it arrived
    from, `digest` is the 32 bytes of the registry digest of the pod's `chute` container,
    returned as `workload.image_digest`. The digest is the one the pod's image reference is
    pinned to, used only when the container runtime holds it for the image ID the container
    runs. A pod without `chutes/chute=true`, with no running `chute` container or running any
    other container gets no quote.
  - For the same pod, `chute_id` and `config_id` are its `chutes/chute-id` and
    `chutes/config-id` labels (UTF-8), returned as `workload.chute_id` and
    `workload.config_id`. A pod missing either label gets no quote.
  - Such a pod's GPU evidence covers exactly the GPUs its `chute` container holds; `gpu_ids`
    is ignored. They are the GPUs the container's device cgroup lets it read or write, from the
    OCI bundle runc created it from (so GPUs given through `NVIDIA_VISIBLE_DEVICES` count as
    well as a device-plugin allocation), mapped to GPU UUIDs through the driver
    (`/proc/driver/nvidia/gpus/*/information`). They must be exactly the container's
    `/dev/nvidiaN` nodes; a container with no GPUs, or whose device cgroup allows every GPU,
    gets no quote. Nor does a pod while any other running `chutes` container can reach one of
    its GPUs.
  - `/devices` for such a pod describes exactly those GPUs, ignoring `gpu_ids`, and is refused
    in the same cases.
  - Other callers (server registration, validators) have no `digest` and get the GPUs they ask
    for, every GPU by default.
- `/attest` returns NVSwitch evidence for every switch the guest has as `nvswitch_evidence`
  (`[]` on a host without NVSwitches). `chutes-nvevidence` gathers GPU and NVSwitch evidence with
  its `gpus` and `switches` commands.
- `cri-list.socket` (`/run/cri-list/list.sock`, readable by the
  attestation service and the admission controller) answers each connection with the container runtime's ready pod
  sandboxes of the `chutes` namespace, running containers and images, and for each running
  `chutes` container its device nodes and device cgroup rules (only those fields of its OCI
  bundle's `config.json`), from `cri-list-helper`. The socket is group `cri-list-clients`
  (gid 10155), which the attestation service and the admission controller join. A still-running container whose
  `config.json` cannot be read fails the answer. The helper takes no input and runs as the new
  `cri-list` account (uid 10154) with `CAP_DAC_READ_SEARCH` under the `sek8s.cri-list` AppArmor
  profile;
  the profile and `/etc/cri-list` are measured. At most 8 helpers run at once and the socket has
  no trigger rate limit (`TriggerLimitIntervalSec=0`).
- The mutating admission webhook sets `allowPrivilegeEscalation: false` and drops all
  capabilities on every container and init container of a new Pod in the `chutes` namespace,
  keeping capabilities the spec adds. The admission policy requires both on Pod creation. Only
  `ALL` (any case) counts as dropping every capability; the webhook replaces any other drop
  list with `["ALL"]`.
- The admission policy refuses a container in the `chutes` namespace whose
  `terminationMessagePolicy` is not `File` or whose `terminationMessagePath` is not
  `/dev/termination-log` (the API server's defaults), or whose probe sets `httpGet.host`,
  `httpGet.httpHeaders` or `tcpSocket.host`.
- Launch token exchange. On a new Pod in the `chutes` namespace, the mutating webhook sends the
  `chute` container's `CHUTES_LAUNCH_JWT` to the validator (`POST
  /instances/launch_config/{config_id}/exchange` via `cvm.chutes.ai`, with the VM's mTLS leaf) for
  a token bound to this server, which the API then requires for the launch. The new token is
  stored as Secret `chute-launch-<config_id>` (key `token`) in `chutes`, owned by the pod's
  controller, and the env entry becomes a `secretKeyRef` to it; the original token moves to the
  Pod's `chutes.ai/launch-token` annotation. Only a token that verifies under `launch-token.pub`,
  has a UUID `sub` and whose `image_oci_digest` is the digest the `chute` container is pinned to
  (as the same webhook call pins it) is exchanged. A Pod whose token is refused, or whose
  exchange or Secret write fails, is denied. The webhook declares `sideEffects: NoneOnDryRun` and
  skips dry runs.
  - New cluster-init step `03-launch-token-writer.sh` creates the `kube-system/launch-token-writer`
    ServiceAccount, allowed only to create Secrets in `chutes`, and on every boot writes a token
    for it and the cluster CA to `/run/admission-k8s` (root:admission, 0440 files).
  - The admission policy checks the launch token's cache path and pinned image against that
    annotation on a Pod whose `CHUTES_LAUNCH_JWT` is a `secretKeyRef`.
  - The admission policy refuses a Pod created in `chutes` whose `chute` container still has
    `CHUTES_LAUNCH_JWT` as a plain value.
- The admission policy requires a new Pod's `chutes/config-id` label to be the `sub` of its
  verified launch token, with or without a cache mount, so the log shipper cannot be pointed at
  another config's pod, and its `chutes/chute-id` label to be the token's `chute_id`.
- The admission policy requires a chute workload's init container (cache-init) to set
  `NVIDIA_VISIBLE_DEVICES=void`, and refuses `CUDA_VISIBLE_DEVICES` and `CHUTES_NVIDIA_DEVICES`
  on it, so it is given no GPUs. Miners must update chutes-miner, which sets the pod's GPUs there.
- The admission controller refuses a new chute Pod while a running `chutes` container (from
  cri-list) holds a GPU its `NVIDIA_VISIBLE_DEVICES` names, so a force-deleted Pod's container
  holds its GPUs until it exits. It checks every Pod created in `chutes`, including the Job
  controller's, and refuses one that names GPUs other than by UUID (`void` and `none` name none),
  names a GPU the driver does not list, or when the GPUs in use cannot be read. Nothing is
  stored; the Job controller retries a refused Pod.
- The admission policy and controller require a chute workload's `chute` container to set
  `NVIDIA_VISIBLE_DEVICES` exactly once, to a literal list of GPU UUIDs, so its GPUs cannot come
  from the image's environment instead.
- The admission policy refuses a chute workload container that requests an `nvidia.com/`
  resource, which would add GPUs outside that check.
- New `chutes-tls-roots` role installs `/etc/chutes/tls/chutes-roots.crt` (measured): the root
  certificates that `cvm.chutes.ai`, `registry.chutes.ai` and `api.chutes.ai` chain to
  (Go Daddy Root Certificate Authority - G2 and GoDaddy TLS Root CA - R1). The file is joined
  from the role's `files/roots/`, one PEM file per certificate.

### Changed
- The NVIDIA container runtime mode is pinned to `jit-cdi` (was `auto`, which resolves to
  `jit-cdi` on toolkit 1.20.2), so a container's GPUs stay in its OCI spec.
- `/attest` returns the GPU evidence as `gpu_evidence` (was `nvtrust_evidence`), beside
  `nvswitch_evidence`.
- Cluster state is created at boot; the image ships none. The image build removes the
  k3s datastore, tokens and credential files (`server/db`, `server/cred`, `server/token`,
  `server/agent-token`, `server/node-token`) and the node password
  (`/etc/rancher/node/password`) along with `server/tls`, and `setup-storage-bind-mounts.sh`
  no longer places a token.
- Cluster credentials rotate on every boot. New `k3s-cluster-reset.sh` runs before k3s starts
  and empties the k3s data, k3s config and kubelet directories on the storage volume except
  for the image's manifests, image archives, registry config and seccomp profiles, and the
  image store. Everything else is set up from this image on every
  boot: k3s extracts its userspace bundle from `/usr/local/bin/k3s` and creates its
  certificate authorities, keys and tokens, the k3s and kubelet config are written again, the
  charts are installed from their archives, and the miner kubeconfig and credentials are
  written again. A kept entry that is a symbolic link, or of the wrong type, stops the boot.
- New `k3s-image-store-reset.sh` runs in `k3s-pre-start.service` after `k3s-cluster-reset.sh`.
  Without running containerd, it removes every image content blob whose sha256 does not match its
  name and anything in the blob directory that is not a single-link regular file named by 64 hex
  digits, then
  replaces the image store with one holding only the checked blobs: containerd's metadata
  database, image and container records, unpacked layers (snapshots) and every other state
  directory are removed. The next pull of an image fetches only its manifest, records the layers
  already on disk without downloading them, and unpacks them again. An image store or blob
  directory reached through a symbolic link, a hash run that fails or does not cover every blob,
  or any other failure, keeps k3s from starting. `k3s-pre-start.service` `TimeoutStartSec` 300 → 900.
- Chutes chart 0.4.0 → 0.5.0 (validator user bindings; the miner user's Secret access moves to
  its own `miner-secrets` role; namespace layout below).
- The Chutes chart is installed into `chutes-system`, which holds its release, its system
  workloads (the agent and the failed-chute cleanup) and `miner-credentials`. The chart creates
  `chutes`, which holds only chute workloads. `03-k3s-miner-credentials.sh` reconciles
  `miner-credentials` into `chutes-system` and `attestation-system`, and admission policy allows
  the agent's `/var/lib/chutes/agent` host path in `chutes-system` only.
- `process-config.py` writes the validated miner ss58 and key to
  `/run/chutes/miner-credentials.json` (root, 0600). `k3s-post-start` stages it to
  `02-chart-values.sh` and `03-k3s-miner-credentials.sh`, which run under new AppArmor profiles
  `sek8s.k3s-init.02-chart-values` and `sek8s.k3s-init.03-k3s-miner-credentials` and read the
  credentials from it rather than from `/var/config`. `sek8s-secrets-deny` denies `/var/config`.
- `sek8s-cache-deny` also denies read and write of the guest's block devices (`/dev/vd*`,
  `/dev/sd*`, `/dev/nvme*`, `/dev/dm-*`, `/dev/mapper/**`, `/dev/nbd*`, `/dev/loop*`) and
  `capability mknod`, in `sek8s.deny-sensitive-default` and the `sek8s.k3s-init.*` profiles.
- The attestation proxy's NetworkPolicies select namespaces by the `kubernetes.io/metadata.name`
  label, which the API server sets on every namespace.
- The chute egress NetworkPolicy's internet rule excludes private, link-local and shared address
  space (10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 100.64.0.0/10) instead of
  only the cluster and service CIDRs, matching the Chutes chart's own egress rules. Chutes keep
  any TCP port to public addresses.
- The chute NetworkPolicies (`chute-attestation-access`, `chute-proxy-access`) are installed by
  the chutes-miner-gpu chart with the `chutes` namespace, instead of from the attestation proxy's
  k3s manifest, where they were applied before the namespace existed.
- The initramfs requires the guest address from the config volume to lie in that private address
  space and clear of the cluster's pod and service CIDRs, and powers the VM off otherwise, on
  debug builds as well.
- The miner user's access to `attestation-system/miner-credentials` moves from the `miner` role
  to a `miner-secrets` role bound to the miner user only.
- The kubeconfig minting moves from `03-k3s-miner-kubeconfig.sh` into
  `/usr/local/bin/k3s-user-kubeconfig.sh`, which takes the cluster user (`CERT_NAME`) and where
  the kubeconfig is stored (`STORE_NAMESPACE`). `03-k3s-miner-kubeconfig.sh` and
  `03-k3s-validator-kubeconfig.sh` each run it for their user.
- Admission policy refuses env entries that use `valueFrom.secretKeyRef` or
  `valueFrom.configMapKeyRef`, and a non-empty `imagePullSecrets`, on pods and pod templates
  created in the `chutes` namespace by the miner or validator user. Volumes and `envFrom` already
  took no Secrets or ConfigMaps there.
- The attestation service's unix socket is created with mode 0660 (`UDS_MODE` in
  `attestation-service.env`; servers accept `UDS_MODE` to bind their socket with a set mode).
  The attestation proxy reaches it through the `tdx-attest` group, as before.
- Connections to Chutes hosts trust the Chutes root certificates
  (`/etc/chutes/tls/chutes-roots.crt`) and nothing else: the boot calls in the initramfs
  (boot attestation, provisioning, key and signing key fetches), the log shipper, the system
  manager's validator calls. The initramfs carries that file in place of the system
  certificate bundle. Other connections, including cosign (which also fetches Sigstore's TUF
  metadata), containerd's image pulls and model downloads, keep the system store.
- The cache tree is accessible to its owner and group only. `setup-cache.sh` sets the cache
  root to mode 2770 and, on every boot, gives owner and group read and write (and search on
  directories) across the tree and removes access for other users; a file is executable only
  if it already was. The system manager creates its directories and downloads with mode 2770.
- Admission policy refuses UID 0 for every container in the `chutes` namespace, including
  the `cache-init` init container, which runs as the pod's user with cache cleaner images
  that create the chute's cache directory themselves.
- Admission policy allows a cache host path only as `/var/snap/cache` or one directory
  directly below it (`/var/snap/cache/<name>`); deeper paths are refused.
- Admission policy refuses `args` on the `cache-init` init container in every pod of the
  `chutes` namespace, not only in chute workloads, so it runs its image entrypoint only.
- Admission policy lets the boot-time cluster admin (`system:masters`) create the resources
  the chart install at boot needs and nothing else of their kind: CRDs named `*.nvidia.com`
  or `*.nfd.k8s-sigs.io`, and the namespaces `gpu-operator`, `monitoring`, `chutes-system` and
  `chutes`.
  Updates and deletes of both stay as they were.
- New cluster-init step `02-helm-chart-install.sh` installs the measured charts from their
  baked archives when there is no `charts-installed` marker for this boot, in spec file-name
  order (`10-gpu-operator`, `20-prometheus`, `30-chutes-miner-gpu`). Charts come only from the
  baked archives, at pinned versions, with `VERIFY` honoured, and a failed chart powers the VM
  off. New `02-chart-values.sh` runs first and
  generates the values that only exist at boot: a chart ships a generator in
  `/etc/chutes/charts/values.d/<spec name>.sh` (measured) and the install passes its output
  with `-f`. The Chutes chart's generator supplies the miner credentials from the config
  volume. The step waits until the admission webhook answers and both webhook configurations
  are registered (each webhook with a caBundle and a loopback URL, the validating one failing
  closed), and fails closed otherwise. Attempts are 35 s apart with a 600 s limit (other boot
  steps keep 300 s), so a short registry or signature-check outage does not power off the VM.
  On a debug build a failed chart ends the step with an error instead, so `k3s-post-start`
  keeps the VM up for diagnosis (`K3S_POST_START_DEBUG`).
- `chutes_gpu_values` is written to `/etc/chutes/charts/values/30-chutes-miner-gpu.yaml`
  (measured) so the build and the install at boot use the same values.
- Clear initramfs-only boot state before switching to the real root: the provision nonce file
  is removed once the `/provision` call returns, and by the storage and VM TLS exit handlers.
- Images from `docker.io`, `gcr.io`, `nvcr.io`, `quay.io` and `registry.k8s.io` require a
  signature by the Chutes cosign key, looked up in `cosign_signature_repository`
  (`registry.chutes.ai/signatures`). With every registry now requiring a signature, a
  pod from any of them is pinned at creation to the digest that was verified. The `parachutes`
  entry is unchanged. The keyless `gcr.io/distroless` entry is removed; those images follow the
  `gcr.io` rule.
- cosign 2.6.3 → 3.1.6.
- k3s v1.35.4+k3s1 → v1.35.11+k3s1, with its system images: pause 3.6 → 3.10.2, CoreDNS 1.14.2
  → 1.15.0, local-path-provisioner v0.0.35 → v0.0.37, metrics-server v0.8.1 → v0.9.1.
- NVIDIA driver 595.71.05 → 595.91.07.
- `nvidia-persistenced` is the first process to open the GPUs at boot.
  `nvidia-persistenced-config.service` loads the driver itself and no longer waits on
  `dev-nvidia0.device`. `nvidia-cdi-refresh.service` (drop-in `10-after-persistenced.conf`) and
  `gpu-verify.service` start after `nvidia-persistenced.service`.
- `setup-storage-bind-mounts.sh` refreshes `/var/lib/kubelet/seccomp` from the image into the
  storage volume on every boot, as it does for the k3s static manifests, so an upgraded VM runs
  the image's seccomp profiles.
- `setup-storage-bind-mounts.sh` exits before touching the storage volume if any directory it
  uses there, or a parent of one, is not a real directory, or if `registries.yaml` or a sync
  marker under `.sync-markers` there is a link or anything but a regular file. Before handing
  `chutes-agent` to uid 1000 it removes everything there but directories and single-link regular
  files. The admission
  controller's `openssl.cnf` is refreshed from the image by content, not size and time.
- `k3s-pre-start` gives k3s the node address the initramfs range-checked
  (`/run/chutes/guest-address`), not the first global address on an interface; it detects the
  address only where no record exists.
- `config-manager` refuses a network config that is not one ethernet interface with one static
  address, or whose address is not the one the initramfs range-checked at boot, which the
  initramfs records in `/run/chutes/guest-address`. Other netplan sections, any `dhcp4` or
  `dhcp6` key, a `routing-policy`, and any route but a default route with a `via` are refused,
  and so is a file with anything but printable ASCII and newlines (in the file and in every
  decoded value), a repeated YAML key, an explicit YAML tag, or a top-level key other than
  `network`.
- IPv6 is disabled on the kernel command line (`ipv6.disable=1`, from
  `/etc/default/grub.d/60-disable-ipv6.cfg`) in debug and production builds; the cluster is
  IPv4-only. The `ipv6_enabled` build variable and its sysctl task are gone.
- On an RTMR3 mismatch, `rootfs-verify` writes the per-file hashes to
  `/run/sek8s/rootfs-verify-files.txt` and prints only the computed and hardware values.
- NVIDIA Container Toolkit pinned at 1.20.2 (`nvidia_container_toolkit_version`;
  `nvidia-container-toolkit`, `nvidia-container-toolkit-base`, `libnvidia-container-tools`,
  `libnvidia-container1`).
- Every package taken from NVIDIA's CUDA repository is pinned to an exact version
  (`roles/gpu/files/nvidia-repo-pins`, including `dkms`, the CUDA toolkit packages,
  `libxnvctrl0`, `libnvshmem3` and `libnvidia-egl-*`), and the build fails if any installed
  package from that repository is at another version or unpinned. `libtdx-attest` is pinned
  (`libtdx_attest_version`). The build requires ansible-core 2.20.1 (`ansible_core_version`) and
  the collection versions in `ansible_collection_versions` (`ansible/guest/requirements.yml`), and
  builds sr25519 with `cargo --locked`. `admission_port` is defined once, in group_vars, and the
  webhook manifests' `config.hash` treats the port as a number whatever the Ansible version.
- RTMR3 also measures `/etc/group`, `/etc/gshadow`, `/etc/ld.so.cache`, `/etc/ld.so.conf`,
  `/etc/ld.so.conf.d`, `/etc/ld.so.preload`, `/etc/python3`, `/etc/python3.12`,
  `/etc/udev/rules.d`, `/etc/tmpfiles.d` and `/usr/libexec`.
- Base image 2026.09.0 → 2026.12.0: Ubuntu cloud image release-20261017, archive snapshot
  20261205T000000Z, guest HWE kernel 7.0.0-31.31~24.04.1 → 7.0.0-44.44~24.04.1.
- Image builds configure apt in `/etc/apt/apt.conf.d/80-build-fetch`: up to 10 retries per
  download, and no translation or command-not-found indexes. The package installs in
  `prepare-image` and `common` are retried up to 5 times, 60 s apart.
- The sandbox (pause) image is set by digest (`k3s_pause_image`), with
  `--pause-image` and in the containerd config template. The build exports it to
  `/etc/chutes/containerd/images/mirrored-pause.tar` (measured), so it is not pulled at
  runtime.
- New `k3s-sync-containerd-assets.sh`, run before `k3s-pre-start.sh` on every boot, places the
  containerd config template and the image archives from `/etc/chutes/containerd/` into the k3s
  data directory on the storage volume, where k3s imports the archives at start. It compares
  by checksum, replaces copies that differ and removes anything else in the archive directory,
  including k3s's import cache, so k3s imports this image's archives on every boot and a volume
  first used with an earlier VM image picks them up on its first boot with this image.
- The mutating admission webhook's `timeoutSeconds` is `admission_webhook_timeout_seconds`
  (30) instead of 5, since it now runs cosign to pin pod images to their verified digest.
- Admission policy refuses image volumes (`volumes[].image`) on pods and pod templates in every
  namespace, so every image reference a pod carries is one the admission controller verifies
  and pins.
- The image build pulls the Chutes, GPU Operator and Prometheus chart archives once into
  `/etc/chutes/charts/archives/` (measured) and installs from them; the boot-time chart
  install uses the same archives. The Chutes chart is pulled with a signature check
  and keeps its `.prov` file, which the install checks again. The GPU Operator and Prometheus
  archives are checked against `gpu_operator_chart_sha256` / `prometheus_chart_sha256`.
- The image no longer registers any Helm repo (`chutes`, `nvidia`, `prometheus-community`,
  `metrics-server`) or carries their cached indexes.
- Admission policy (new `chute_identity.rego`) in the `chutes` namespace:
  - Every Pod and Job carries `chutes/chute=true`, whoever creates it; Deployments,
    StatefulSets, DaemonSets, ReplicaSets and CronJobs are refused.
  - On Pod UPDATE, `chutes/*` labels and container images may not change.
  - A chute workload runs only the `chute` container and at most the `cache-init` init
    container, with no `shareProcessNamespace`, `PATH`/`HOME` env, `workingDir` or
    `subPath`/`subPathExpr`; the `chute` container mounts only at `/cache`, `/tmp` and
    `/dev/shm`, and `cache-init` only at `/cache`. Every container runs as uid 1000 (pod
    `runAsUser` and any container override), the pod sets `runAsGroup: 1000`, and group IDs are
    1000; `sysctls`, `seLinuxOptions`, `appArmorProfile` (and its annotation), `procMount`,
    `hostUsers`, `hostAliases`, `priorityClassName` and `dnsConfig` are absent; `dnsPolicy` is
    `ClusterFirst`; the only tolerations are the `node.kubernetes.io/not-ready` and
    `node.kubernetes.io/unreachable` NoExecute ones pod admission adds; `runtimeClassName` is
    `nvidia` if set.
  - No container created by a user sets `args`.
- A per-chute cache mount (`/var/snap/cache/<chute_id>`) is admitted only with a launch token
  (`CHUTES_LAUNCH_JWT` in the `chute` container) that verifies: ES256 under the new
  `launch-token.pub` from the signing-key bundle, issuer `chutes`, `chute_id` equal to the path.
  For a cluster user's Pod or Job the token must not have expired; for every Pod carrying a
  token, with or without a cache mount and including one a controller creates, its
  `image_oci_digest` must be the digest the `chute` container is pinned to. `fetch-signing-keys` requires `launch-token.pub`, and the admission controller passes it to
  OPA (`LAUNCH_TOKEN_PUBLIC_KEY_PATH`).
- System images verify under a separate key, `cosign/system.pub` from the signing-key bundle:
  `docker.io/parachutes`, and the images of `docker.io`, `gcr.io`, `registry.k8s.io`, `nvcr.io`
  and `quay.io` looked up in the signature repository. Chute images (`registry.chutes.ai` and
  every other registry) keep `cosign/chutes.pub`. Admission accepts an image only under the key
  its place calls for: in `chutes`, the `containers` list under `chutes.pub` and every other
  container (init, ephemeral) under `system.pub`; in every other namespace, `system.pub` only.
  `fetch-signing-keys` requires
  `cosign/system.pub` and no longer `cosign/dockerhub.pub`; `DOCKERHUB_PUBLIC_KEY_PATH` is now
  `SYSTEM_PUBLIC_KEY_PATH`.
- `fetch-signing-keys` verifies each bundle key against its entry in the bundle's new
  `bound_signatures`: the root key's signature over the entry's name, a zero byte, then the key
  bytes, so a key is accepted only under the name it was signed for. The bundle's `signatures`,
  over the key bytes alone, are no longer read; images before 1.6.0 still verify those.
- Admission policy refuses `hostPort` and `hostIP` for users in every namespace.
- Admission policy (new `nodes.rego`) refuses cluster users outside the `system:` identities,
  such as the miner and validator users, any change to a Node: its labels, annotations, spec or
  status, and creating or deleting one. `nodes/status` is sent to the validating webhook. The
  Chutes chart no longer grants `nodes/status`. Adding a node needs a chutes-miner release that
  no longer labels it.
- The rule that users may only rollout-restart Deployments and DaemonSets (a `restartedAt`-only
  change) applies in every namespace, including `chutes`.
- The initramfs opens every LUKS volume (root, storage, cache, including a volume it has just
  formatted) from a copy of its header in tmpfs, used as a detached header, after checking that
  copy. Any other layout than the one the image writes is refused: LUKS2, aes-xts-plain64
  keyslots with 512-bit keys and a sha256 AF, one aes-xts-plain64 crypt segment at the standard
  16 MiB offset running to the end of the device, without integrity, pbkdf2-sha256 digests, no requirements or flags, and no tokens except the root
  volume's first-boot token. Passphrase rotation and the first-boot token removal change that
  same copy and write it back to the device with `luksHeaderRestore`; a failed write leaves the
  copy and the device unchanged. The copies are removed before the initramfs hands over `/run`.
- `/var/config` is mounted `ro,nosuid,nodev,noexec,nosymfollow`, so no file on the config
  volume is read through a symlink. `process-config.py` reads only regular files and does not
  follow symlinks.
- The image build fails if the initramfs carries a system CA store or lacks
  `/etc/chutes/tls/chutes-roots.crt`. `fetch-signing-keys` takes the roots path from its own
  constant only. Every curl call in the initramfs passes `--capath /etc/chutes/tls` with the
  roots file, so curl does not also trust its compiled-in CA directory.
- The k3s unit reads its environment only from the measured
  `/etc/systemd/system/k3s.service.env`, no longer from `/etc/default/k3s` or
  `/etc/sysconfig/k3s`.
- k3s reads its registry config from `/run/rancher/k3s/registries.yaml` (`private-registry`),
  which config-manager writes each boot from the image's `/etc/rancher/k3s/registries.yaml` plus
  the miner's Docker Hub auth, root-only on tmpfs. `/etc/rancher/k3s/registries.yaml` is no
  longer written at boot and is measured; k3s-pre-start stops if the `/run` copy is missing.
- RTMR3 measures `/etc/admission-controller/admission.env` (the admission controller's
  environment file; the list named `admission-controller.env`) and `/etc/default/gpu-verify`.
- kube-apiserver takes its authorization chain from the structured
  `/etc/admission-controller/authorization-config.yaml` (`--authorization-config`, measured):
  Node, then the admission controller's webhook, then RBAC. The webhook is asked only about pod
  logs in the `chutes` namespace from users outside `system:masters`, with
  `failurePolicy: Deny`, so those requests are refused when it cannot answer. k3s-pre-start
  stops if this file or the Secrets encryption config is missing.
- The image build fails if k3s cluster state (datastore, certificates, tokens, node password,
  kubeconfigs, agent keys) is left after the k3s cleanup.
- On production builds `k3s-post-start` powers the VM off when the unit fails after its
  restarts (`FailureAction=poweroff-force`), covering exits before its own poweroff.
- Chutes Pods run under the `user-workload.json` seccomp profile, set at pod level by the
  mutating webhook. Admission policy requires it on every Pod in the `chutes` namespace and
  accepts no other profile at pod or container level, in a Pod or a pod template. The profile
  also refuses `unshare` and `clone`
  with `CLONE_NEWUSER` and answers `clone3` with `ENOSYS`, so the C library falls back to
  `clone`.
- Admission policy for Services in the `chutes` namespace created or updated by users: the
  selector may not be empty, the type is `ClusterIP` or `NodePort`, and `externalIPs`,
  `loadBalancerIP` and `loadBalancerSourceRanges` are not set.
- OPA listens only on the unix socket `/run/opa/opa.sock` (mode 0660 in a 0750 `opa:opa`
  directory), which the admission controller reaches through the `opa` group; nothing listens on
  TCP 8181. OPA runs with `--authorization=basic` and a `system.authz` policy that answers only
  queries (`POST /v1/data/...`) and `GET /health`, so no policy or data can be written, listed or
  deleted through its API. The admission controller takes the socket from `OPA_SOCKET`.
- The admission controller does not start when the cosign registry config cannot be parsed,
  has the wrong shape or an invalid entry, or has no rule for registries it does not list
  (`registry: "*"`, which also rules out an empty rule set). The cosign validator refuses an image
  no rule covers, in every namespace.
- The first boot step no longer re-encrypts and purges the k3s datastore, which is new every
  boot. It checks that every secret and configmap row is encrypted, including old revisions and
  deleted entries, and powers off the VM if one is not.
- `03-k3s-validator-auth.sh` only creates the `validator-auth` Secret; it no longer restarts the
  attestation proxy, whose pod waits for the Secret on the new cluster and starts with it.
  `02-k3s-label.sh` labels the node every boot without a run-once marker.

### Fixed
- A cosign run that times out is treated as a temporary failure, not an invalid signature, so
  the next admission retry verifies the image again. Before, the timeout was cached as an
  invalid signature, and pods using the image were refused for minutes.
- `/attest` for a caller that lists GPUs returns evidence for just those GPUs when an ID is
  repeated. A repeated ID counted towards "every GPU", which returned evidence for all of them.
- The attestation service reads `chutes-nvevidence` output while the command runs, so evidence
  larger than a pipe no longer hangs it, and kills a run that exceeds
  `NVEVIDENCE_TIMEOUT_SECONDS` (default 60).
- The admission controller treats a cosign run as rate-limited or the registry as unavailable
  only when cosign fails, from its error output, and only on phrases an image name cannot
  contain, so an image named like a rate limit no longer blocks verification of others.

### Removed
- Cluster-init steps `01-k3s-node-cleanup.sh`, `04-helm-chart-upgrade.sh` and
  `98-clear-terminal-pods.sh`, with the `sek8s.k3s-init.04-helm-chart-upgrade` AppArmor
  profile. The k3s datastore is new every boot, so there are no old nodes, stale pods or
  installed charts to clean up or reconcile; `02-helm-chart-install.sh` installs the charts.
- `setup-storage-bind-mounts.sh` no longer deletes the admission webhooks and k3s addon
  records from the k3s datastore at boot; `k3s-cluster-reset.sh` removes the datastore before
  k3s starts.
- The `docker.io`, `docker-compose`, `nginx` and `redis` packages, which nothing in the guest
  used (k3s runs its own containerd), the NVIDIA runtime configuration for Docker, and
  `/etc/docker/daemon.json` from the RTMR3 measured paths.
- The attestation proxy's `wait-for-attestation-socket` init container and the
  `busybox_image_tag` variable. The proxy's startup probe (`/health`, which answers 503 until the
  attestation socket exists) holds the pod back until the socket is bound.
- The attestation service's `GET /quote` and `GET /tdx/quote`, which returned a bare quote;
  `/attest` returns the quote with the GPU evidence on both TDX and SEV-SNP.
- The attestation service's `GET /nvtrust/evidence`, which returned GPU evidence alone and was
  used only by chutes libraries before 0.6.0; `/attest` returns the GPU evidence with the quote.
- The containerd config template no longer carries a `SeccompProfile` line; the kubelet applies
  the profile from the Pod spec.
- The `automountServiceAccountToken` exemption for the agent in the `chutes` namespace, in the
  admission policy; the agent runs in `chutes-system`.
- `process-config.py` no longer copies the miner credentials to
  `/var/lib/rancher/k3s/credentials`; nothing read them there. The miner hotkey still reaches
  system-manager through `/etc/system-manager/miner.env`.
- `k3s-images-helper pull` subcommand (no caller; the helper's profile grants it no network).

## [1.5.0] - 2026-10-10

### Added
- The guest image boots on both Intel TDX and AMD SEV-SNP hosts. The initramfs loads
  `tdx_guest` or `sev-guest` (`load-tee` replaces `load-tdx`) and produces the matching
  evidence (a TDX quote or the raw SEV-SNP report) for boot attestation and `/provision`, in
  the API's existing `quote` field. A udev rule gives the attestation service access to
  `/dev/sev-guest`.
- SEV-SNP guests verify the root filesystem at boot. `rootfs-measure` hashes the same measured
  paths on both platforms; TDX extends RTMR3 with the final hash as before, while SNP, which has
  no RTMR3, requires it to equal the hash of the canonical manifest baked into the measured
  initramfs and powers off otherwise (a file added, removed or changed offline, or a missing
  manifest). The verified hash is left in `/run/sek8s/rootfs-digest`, and `rootfs-verify`
  re-checks the root against it after the bind mounts.
- The config volume can carry the hotkey's 64-byte sr25519 private key (`miner-private-key`,
  128 hex characters) instead of `miner-seed`, for current Bittensor hotkey files that have no
  `secretSeed`. Exactly one of the two is allowed; a volume with both fails before boot
  attestation. The initramfs signer, `process-config.py` (`MINER_PRIVATE_KEY` in
  system-manager's `miner.env`), the `miner-credentials` secret (`privateKey` or `seed`, never
  both), the attestation proxy and the admission policy all accept it. Switching keys removes
  the other's copy. Seed-only VMs produce the same files and a byte-identical secret.
- The chutes-miner-gpu chart moves to 0.4.0, which reads `privateKey` from the secret; chart
  0.3.0's agent cannot start on a private-key VM.

### Changed
- Every file the guest build downloads is pinned by SHA-256 as well as version: the k3s
  installer (now fetched from the pinned k3s release tag rather than `get.k3s.io`, with
  retries) and binary, helm, OPA, cosign, the Intel SGX repository key, NVIDIA's cuda-keyring
  and the root signing public key (`root_signing_key_sha256`; rotating the key is now a
  commit). A changed or tampered upstream asset fails the build instead of being measured
  into the image.
- Root-filesystem measurement is renamed for what it does on both platforms: role and initramfs
  script `rootfs-measure` (formerly `rtmr3-measure`), post-mount check `rootfs-verify` /
  `rootfs-verify.service` (formerly `rtmr3-verify`), canonical manifest `/etc/rootfs-manifest`
  (formerly `/etc/tdx-rtmr3-expected-hashes`), and the measured-file walk `tee-measure`
  (`/usr/local/bin/tee-measure`, `/etc/tee-measure.conf`; formerly `tdx-measure`). The
  `tdx-measure` fork that computes MRTD/RTMR0 keeps its name.
- `nvidia-tee.service` replaces `nvidia-tdx.service` ("TEE GPU setup"); it marks the CC GPUs
  ready on both TDX and SEV-SNP.
- `process-config.py` requires `miner-ss58` and exactly one key. A volume with no credentials,
  a partial set or both keys fails at config processing; previously missing credentials were
  treated as "benchmark mode" and the VM powered off later in k3s setup.
- The initramfs signer rejects a `0x`-prefixed seed. `process-config.py` already rejected one,
  so such a VM used to pass boot attestation and the LUKS rotation and then fail in userspace;
  it now fails before attestation.
- The build writes the image-set manifest before computing measurements, since
  `measurements generate` now checks the guest firmware against the one the manifest records.

### Fixed
- A guest build always starts from a fresh build VM and the image the playbook chose. `run-vm`
  used to resume any `tdx-build` VM left behind unless `NO_CACHE` was set. The GPU checkpoint is
  now named by a hash of the roles and vars that produce it (`resume-checkpoint` role) instead
  of by guest version, so a checkpoint is reused only when those inputs are unchanged, and
  `tee-gpu-vm.yml` no longer shares one with `chutes-miner-vm.yml`.
- Production builds failed on a fresh Ubuntu 26.04 build host at `prepare-boot-image`'s root
  backup: LUKS encryption copies the root out and back with `rsync`, which the 26.04 server image
  no longer ships and nothing installed. `virt-host-prereqs` now installs it.
- Nonces must be exactly 64 hex characters everywhere they are validated. The initramfs
  checks the nonce and certificate hash before building the report data; it used to truncate
  the pair to 128 characters, shifting the certificate hash so the API rejected the evidence
  without saying why. The guest's quote and GPU-evidence services (`sek8s.nonce`,
  `chutes_nvevidence`) no longer accept whitespace inside a nonce.
- Debug images no longer ship the build host's SSH public key in root's `authorized_keys`; it is purged as in production. Root password login is unchanged.

## [1.4.1] - 2026-09-20

### Changed
- **Boot measurements change in this release.** `panic=0` is part of the direct-boot
  kernel cmdline, so images built from 1.4.1 must be re-registered; the 1.4.0 values will
  not match.

### Fixed
- RTMR3 no longer drifts after a VM's first boot. `nvidia-persistenced-config.service`
  generated its systemd drop-in at boot under `/etc/systemd/system`, which 1.4.0 added to
  the RTMR3 measured path list. The boot-time gate only hash-checks paths already in the
  build manifest, so the new file passed unnoticed while still changing the chain digest:
  every VM attested its registered RTMR3 on the first boot and a different value on every
  boot after, in two fleet-wide variants depending on whether NVSwitch was detected. The
  drop-in is now static and baked into the image, and only the persistence flag varies,
  passed as `NVPD_FLAG` through an env file under `/run` (tmpfs, outside the measured
  set). NVSwitch and non-NVSwitch hosts now measure identical bytes and share one RTMR3.
- A failed boot no longer drops to an interactive root shell on the guest console. The
  kernel cmdline now carries `panic=0`, which stops the initramfs `panic()` handler from
  spawning one (and selects halt over a reboot loop). The existing `systemd.mask=` console
  hardening could not cover this: systemd never runs when the initramfs cannot mount root.
  The initramfs is writable in RAM and RTMR1 covers it only as loaded, so a shell there
  could have neutered the RTMR3 measurer before letting the boot continue.
- `fetch_key_and_unlock` is fail-closed from its first line. Its config validation could
  exit before the cleanup trap was installed, and `run_scripts` does not abort the boot on
  a non-zero init-premount script — so that exit fell through to `mountroot` with no root
  device instead of powering the VM off. An early trap now covers the whole script,
  including a failure to source its own helpers. The debug image remains deliberately
  fail-open.

## [1.4.0] - 2026-09-17

### Added
- **Boot-time miner-hotkey proof-of-possession (guest side).** A small, static, pinned-toolchain (musl) sr25519 signer (`src/sr25519`; Schnorr/Ristretto, which openssl cannot do) is built and staged into the guest initramfs (measured into RTMR2). The boot flow now derives the hotkey from the config-volume seed (`/run/tdx-config/miner-seed`) rather than trusting the claimed `miner-ss58`, and signs each chained server nonce — `/boot/attestation`, `/provision`, and `/provision/confirm` — sending the sr25519 proof in `X-Chutes-Signature`. This closes a cross-miner LUKS-brick vector where a peer could assert a victim's `(hotkey, vm_name)` and rotate its passphrase. The seed is stashed to `/run` for the init-bottom calls and shredded before the initramfs `/run` is moved into userspace. Pairs with a matching server-side signature check (chutes-api). Also fixes a migration miss: root-rotation confirm now uses `/provision/confirm` (the legacy `/luks/confirm` is deprecated).
- **Reproducible builds from public inputs.** The root RSA public key is fetched from R2 at build time (`root_signing_key_url`) instead of a required local file, and a new `ansible/guest/inventory-reproduce.yml` builds the prod image with only non-secret inputs (published LUKS passphrase, R2-fetched key) so an independent party can reproduce the image and verify the published measurements.
- New initramfs script `write-validator-auth` (init-bottom) writes the per-VM ephemeral validator auth SS58 to `/run/chutes/validator-auth.env` — directly in the initramfs `/run` tmpfs, which `initramfs-tools` moves to the real root's `/run` before exec'ing init. The file is fully ephemeral (cleared on every reboot, never touches the root filesystem), and the write logic is measured into RTMR2. VM powers off on invalid or missing SS58.
- New cluster-init script `03-k3s-validator-auth.sh`: creates or updates the `validator-auth` K8s Secret in the `attestation-system` namespace with the per-VM ephemeral SS58 on every boot (no run-once marker), then restarts the attestation-proxy DaemonSet to apply the new `ALLOWED_VALIDATORS` value. Added to `SECURITY_CRITICAL_SCRIPTS` so a failure causes VM poweroff.
- `system-manager.service` now loads `/run/chutes/validator-auth.env` as a second `EnvironmentFile`. Since this file is ephemeral and can never be present if `write-validator-auth` did not run, the service correctly fails to start if the initramfs script was skipped — safe failure by design.
- RTMR3 measurement hardening: added `/etc/system-manager/system-manager.env`, `/etc/admission-controller/admission-controller.env`, `/etc/admission-controller/cosign-registries.json`, `/etc/docker/daemon.json`, `/etc/rancher/k3s/registries.yaml`, `/etc/hosts`, and `/etc/tdx-luks.conf` to `tdx-measure-miner.conf`. These were previously unmeasured, allowing offline tamper of registry allowlists, cosign config, or attestation endpoints without detection.
- New Ansible role `apparmor-hardening`: installs AppArmor profiles, abstractions, systemd drop-ins, and a boot-time profile verification service (`lock-mac-caps.service`).
- AppArmor abstraction `sek8s-cache-deny`: denies shell/interpreter access to the HF model cache volume (`/var/snap/cache/`). Debug builds use `audit deny` for kernel audit logging; production builds use silent `deny`.
- AppArmor abstraction `sek8s-secrets-deny`: denies shell/interpreter access to boot secrets (`/run/chutes/`), containerd socket, k3s token, and miner credentials.
- AppArmor profile `sek8s.system-manager`: named profile applied via systemd `AppArmorProfile=` — grants cache rw, credential read, containerd socket, and network access.
- AppArmor profile `sek8s.setup-cache`: named profile for the setup-cache service — grants cache rw and coreutils, no network or credentials.
- AppArmor profile `sek8s.deny-sensitive-default`: auto-attaches to common shells, interpreters, and data-transfer tools (bash, dash, sh, cat, cp, tar, rsync, curl, wget, perl, etc.) — includes both deny abstractions to block access to protected paths.
- `verify-apparmor-profiles.service`: oneshot that verifies all sek8s AppArmor profiles are loaded in enforce mode at boot. Powers off the VM on failure.
- RTMR3 progress logging: per-directory collection progress and periodic hashing progress (every 200 files) logged to `/dev/kmsg` during the expanded measurement phase.
- `ansible/guest/roles/luks/files/initramfs/luks-helpers`: shared initramfs shell library with `write_key_file`, `shred_key_file`, `luks_add_key`, `luks_remove_key` — sourced by both `fetch_key_and_unlock` (init-premount) and `setup_storage` (init-bottom).
- Root LUKS passphrase rotation in `fetch_key_and_unlock` (init-premount): detects first-boot LUKS2 token (id 15, type `chutes-first-boot`), sends `first_boot` flag in boot attestation POST, enforces mandatory rotation on every boot — adds new key slot, confirms with API, then kills all pre-existing slots by number to ensure no stale keys remain on the device.
- `ansible/guest/roles/rtmr3-measure/files/tdx-measure-miner.conf` and `tdx-measure-gpu.conf`: extended RTMR3 measurement coverage to additional filesystem paths not previously included:
  - `/usr/lib/systemd/system`
  - `/etc/fstab`
  - `/var/spool/cron/crontabs`
  - `/etc/init.d`
  - `/etc/rc.local`
  - `/root/.bashrc`, `/root/.bash_profile`, `/root/.profile`
- `tdx-measure-gpu.conf` aligned to the same measurement tiers as `tdx-measure-miner.conf`: systemd unit dirs, ld.so config, modprobe, sysctl, profile, environment, fstab, crontabs, init scripts, root shell startup files, and the `/usr/local/bin`, `/usr/local/sbin`, `/usr/bin`, `/usr/sbin`, `/usr/local/lib` binary tiers.
- `ansible/guest/roles/signing-keys/` — new role for root-of-trust PGP key installation and initramfs key-fetch machinery.
- `vm-tls` role with `setup_vm_tls`, an initramfs `init-bottom` script
  (`PREREQ=setup_storage`) that owns the full VM mTLS cert lifecycle — per-boot
  4096-bit VM root CA generation, validator registration
  (`PUT /servers/{vm_name}/vm-root-ca`, TDX-attested, mTLS using the CA cert
  itself as the client credential), attestation-proxy server cert, registry mTLS
  client cert, and `ca.key` deletion — all within the RTMR2-measured initramfs
  before `pivot_root`. `ca.key` never exists in userspace.
- Attestation proxy server cert (`/run/chutes/proxy-tls/server.{key,crt}`) and
  registry mTLS client cert (`/run/chutes/registry-tls/client.{key,crt}`)
  generated on tmpfs each boot; containerd reads the client cert for direct mTLS
  pulls from `registry.chutes.ai`, and cosign reads it via
  `/etc/docker/certs.d/registry.chutes.ai/` symlinks.
- `sek8s.attestation-proxy` AppArmor profile confining the proxy container to
  its required paths; added to the apparmor-hardening install/verify wiring and
  to the RTMR3 measurement chain (`tdx-measure-miner.conf`).
- **Build-time RTMR computation** — `chutes-miner-vm.yml` now computes all expected
  build-time RTMRs (1, 2, 3) from the finalized image before LUKS encryption, in one
  `compute-rtmrs` role that composes `stage-boot-artifacts`, `compute-rtmr3`,
  `tdx-measure` (fork provisioning), and `compute-rtmr1-2`. Emits `<image>.rtmr1`,
  `.rtmr2`, `.rtmr3` (bare uppercase hex). RTMR1/2 are version-level
  (topology-independent) and come from the prod image — the debug image's initrd
  differs, so its RTMR2 would be wrong. The role ensures its own build-host
  prerequisites (`libguestfs-tools`, `git`, and `cargo` only when the build user has
  none); `tdx-measure` clones/builds the `chutesai/tdx-measure` fork (reusing an
  existing checkout), overridable via `tdx_measure_bin`.
- **`stage-boot-artifacts`** — extracts the direct-boot kernel/initrd/cmdline from the
  finalized image once and persists them next to it as `<image>.vmlinuz`, `.initrd`,
  `.cmdline`. Published to R2 with the qcow2 and read by both `compute-rtmr1-2` (build)
  and the launcher (deploy), so the pinned RTMR1/2 match the running VM by construction.
- **`capture-measurement-baseline.yml`** — a local build-server step that captures the
  offline-measurement baseline (the RTMR0 inputs) from the freshly-built debug image:
  copies it to `/tmp` so the publishable artifact is never mutated, TDX-boots the copy,
  captures the CCEL + fw_cfg ACPI/SMBIOS preimages into the top-level
  `measurements/<version>/`, verifies the CCEL actually landed, and tears down.
- **`guest-tools/measurement/`** — offline RTMR0 measurement/verification tooling:
  `ccel_replay.py` (CC event-log parse + SHA-384 RTMR replay, with a per-register
  `diff`), `capture-measurement-artifacts.sh` (capture the CCEL + preimages),
  `extract-measurements.sh` (report a running guest's live MRTD + RTMR0-3 from a fresh
  quote), and `utils/` (SMBIOS-event preimage matcher, per-table ACPI byte-diff). Reuses
  the launcher's QEMU-arg builders and the `virtee/tdx-measure` fork.
- **`docs/specs/tdx-measurement-verification.md`** — how TDX guest measurements are
  structured, why RTMR0 is the only per-topology register, and how they are
  independently reproduced and verified.
- **Chute log shipper service (guest image, Phase 1).** New `chute-log-shipper` systemd service +
  Ansible role in the attested guest image, running the `sek8s.log_shipper` agent as a dedicated
  non-root uid. Ships crash/warmup logs of chute pods to the validator before instance registration.
  - New Ansible role `chute-log-shipper` (registered in `chutes-miner-vm.yml`): hardened systemd
    unit, rendered env, a restricted `crictl-pods-helper` wrapper (read-only `pods`/`ps` JSON), the
    dedicated uid, and boot wiring (group/ACL for the CRI socket + `/var/log/pods` + the registry-tls
    leaf, cursor/checkpoint state dir). No new leaf is minted — a boot-time path unit re-groups the
    existing per-boot CVM mTLS leaf for the service's uid.
  - `sek8s.chute-log-shipper` AppArmor profile delivered via `apparmor-hardening`, confining the
    service to the chute log paths, the registry-tls leaf, the checkpoint dir, and egress to the
    validator. The CRI socket is **not** reachable from the service profile: pod discovery execs
    `crictl-pods-helper`, which transitions into a `crictl` child profile that holds the socket
    and nothing else, so a compromised shipper cannot drive the container runtime.
  - **Measurement:** adds guest image content (package + systemd unit + crictl wrapper + AppArmor
    profile) → shifts **RTMR3**. Regenerate expected-measurement baselines before rollout.
- RC gate for debug/RC VMs: the debug image boots a fail-open initramfs that provisions
  against the production network (validator auth, VM root CA registration, k3s encryption)
  by proving possession of an authorized operator key — a detached RSA signature over the
  boot nonce sent in `X-Operator-Signature`. Only an authorized operator can bring a debug
  VM up against prod, and it can never join real traffic; the debug initramfs carries a
  distinct measurement (registered `rc: true`).
- Offline per-topology RTMR0 generation (`guest-tools/measurement/generate_measurements.py`,
  wired via the new `compute-rtmr0` role): reconstructs RTMR0 for every supported GPU
  topology by splicing per-topology events from the `tdx-measure` fork into a captured
  baseline CCEL — no per-topology hardware boot. `measurement_profile` selects one profile
  or, when empty, all profiles.
- Debug images now compute full RTMR1/2/3 (registered `rc: true`) so they attest under the
  RC gate.
- **Fully offline RTMR0 generation.** The `tdx-measure` fork now self-generates the
  complete 15-event RTMR0 for each topology — firmware (MRTD/CFV/secure-boot), the
  QEMU-generated ACPI (loader/rsdp/tables), the `etc/extra-pci-roots`/BootMenu/bootorder
  fw_cfg events, and the SMBIOS handoff — with **no captured CCEL and no TDX hardware**.
  `measurements=offline` now yields COMPLETE measurements on any x86-64 host; the
  `capture-ccel` step is retained only as a `measurements=full` cross-validation against a
  real quote, not a build dependency.
- **Cross-host measurement determinism via the topology fingerprint.** RTMR0 is the only
  CPU-dependent measurement, and only two things move it: the guest vendor drives QEMU's
  SRAT memory-map (AMD guests get a 1 TiB memory hole) and the CPUID leaf-1 becomes the
  SMBIOS Type-4 Processor ID. Offline measurement generation pins the fingerprint's
  `cpu_vendor` into the measurement `-cpu` and patches `cpu_processor_id` into the dumped
  SMBIOS via the fork, so any host — including non-Intel — regenerates the exact production
  RTMR0. (phys-bits was measured to not affect RTMR0 and is not carried.) Launch keeps
  plain `-cpu host` (real silicon, features, transparency).
- The launcher **refuses to boot a host whose fingerprint isn't in the profile's baselined
  set** (exact match on CPU + mem + device layout) — one check that subsumes the former
  separate CPU-identity guard; an unbaselined host's RTMR0 would diverge and never attest.
  A profile whose fingerprint is a placeholder (`cpu_processor_id=None`, pending a
  discover-profile.sh capture) never matches a live host, so it is refused until captured.
- `/opt/sek8s/venv` is measured into RTMR3. It is the interpreter and dependency tree every sek8s
  service executes through (`attestation-service`, `admission-controller`, `system-manager`,
  `system-status`, `chute-log-shipper`), so while `/opt/sek8s/src` pinned our own code, the
  third-party packages underneath it were unmeasured — offline tampering there is code execution
  inside the attestation service with the measured registers unchanged, since a quote is only as
  meaningful as the code that chooses its `REPORTDATA`.
- `/etc/overlayroot.conf` and `/etc/overlayroot.local.conf` are measured. Both are removed or
  neutralised at build time; a missing path contributes nothing to RTMR3, so measuring them means
  a reappearance changes the measurement and fails the boot gate.
- **`playbooks/base-image.yml` builds the pinned base image** — the Ubuntu cloud image plus the
  `common` package set — as a versioned, hash-pinned artifact the guest build consumes. This is the
  input the guest build could not otherwise pin: `/usr/lib`, `/usr/bin` and `/usr/sbin` are ~80% of
  the ~49,600 files measured into RTMR3 and come almost entirely from here, while the Ubuntu archive
  and the Intel SGX repo carry no version pins. Freezing them into a published artifact makes the
  guest build reproducible without requiring every upstream to stay still.
  - Separate playbook because it runs on a different clock: the base image changes when the package
    set is deliberately bumped, the guest image changes with every code change. Versioned
    independently (CalVer — the artifact is "the archive as of roughly this date"), with old
    versions retained so a measurement published months ago stays verifiable.
  - Refuses the rolling `releases/<ver>/release/` Canonical path and requires a dated respin, so the
    layer itself is rebuildable from the same bytes later.
  - Emits `.sha256` and `.provenance` sidecars. The provenance records only what is *not* recoverable
    by inspecting the image (which Canonical respin, which snapshot, which commit) — package
    contents are already inspectable via `dpkg -l` / `dpkg -V`.
- The guest build no longer runs the `common` role at all — those packages come from the base
  layer. Running it a second time would have defeated the layer: its packages are unpinned, so
  anything absent from the layer would install at whatever version the archive served that day.
  The build **fails loudly** when `base_image_version`/`base_image_sha256` are unset rather than
  falling back to an unpinned upstream fetch; a silent fallback produces a different image with
  different measurements while looking like a normal success.
- The base image is fetched with `aria2c -x 16` instead of a single HTTP stream. One stream caps at
  roughly 30 MB/s to the CDN regardless of available bandwidth, so the 6.7GB layer took 3m40s on
  every `NO_CACHE` build. The pin is still enforced (`--checksum=sha-256=`), and a cached image is
  hashed first so a matching one is not re-fetched and a stale one is replaced. `file://` and other
  transports keep the single-stream path, since aria2c rejects them and parallelism would not help
  a local copy.
- `virt-host-prereqs` now verifies the build VM's SSH keypair and `/dev/kvm` before anything is
  downloaded. Both were needed several roles later by `run-vm`, and neither failed usefully: a
  missing key surfaced as a file-lookup error while rendering cloud-init, and missing KVM did not
  fail at all — the build fell back to software emulation and took hours instead of ~30 minutes,
  with no symptom beyond appearing to hang.
- **`docs/reproducing-measurements.md`** — how a third party independently reproduces the guest
  image measurements and compares them to the published set. Covers host prerequisites (and why
  `build-setup.yml` is the wrong tool for someone else's machine, since it rewrites apt sources and
  installs Docker), the root/`HOME=/root` requirement the plays assume, which misconfigurations the
  preflight catches versus the two it does not (a missing SSH keypair, and no KVM — which silently
  falls back to emulation rather than failing), and how to diff `/etc/tdx-rtmr3-expected-hashes` to
  name the responsible files if measurements disagree.

### Changed
- Intermediate cache layers (`*-prepared.qcow2`, `*-gpu.qcow2`) moved from `image/<env>/` to a
  shared `image/checkpoints/`, keyed on `vm_version` + the base image version. Nothing at or before
  the GPU checkpoint reads `build_env` or `debug_build` — the layers are identical across envs and
  variants — so a prod and a debug build now share one checkpoint instead of each building its own,
  the same way both already share one base image under `base/<version>/`. Keying on the base image
  version still prevents reusing a cache derived from a different base.
- Renamed Ansible inventory vars: `cosign_public_key_path` -> `cosign_chutes_public_key_path` (`~/.cosign/chutes.pub`) and added `cosign_dockerhub_public_key_path` (`~/.cosign/dockerhub.pub`)
- Renamed admission controller env vars: `CHUTES_COSIGN_PUBLIC_KEY_PATH` -> `CHUTES_PUBLIC_KEY_PATH`, added `DOCKERHUB_PUBLIC_KEY_PATH`
- Generalised `_require_ctx_key` to validate against a set of trusted key paths (`required_key_paths`) rather than a single path
- `chutes_chart_version` bumped from `0.2.7` to `0.3.0` (`chutes-miner-gpu` Helm chart). The new chart replaces the per-validator nginx `map` routing with a single static `set $upstream_host` directive and a single `chutes-registry` NodePort Service, required for the static `localregistry.chutes.ai` hostname. See [chutes-miner#134](https://github.com/chutesai/chutes-miner/pull/134).
- Registry hostname decoupled from the validator hotkey: all `{{ validator | lower }}.localregistry.chutes.ai` references replaced with the static hostname `localregistry.chutes.ai` across k3s-prereqs.yml, registries.yaml.j2, configure-cosign.yml, opa-config-data.json.j2, cosign-registries.json.j2, admission-controller/defaults/main.yml, and system-manager.env.j2. Validator hotkey rotation no longer invalidates cosign signatures or requires a VM rebuild.
- `fetch_key_and_unlock` (initramfs, init-premount): now parses `vm_auth_ss58` from the boot attestation API response and saves it to `/run/chutes/validator-ss58` (mode 600). Boot fails with poweroff if the field is absent from the response.
- `proxy-manifests.yaml.j2`: removed the baked-in `validator-auth` Secret definition (it contained a hard-coded validator hotkey and is in the RTMR3-measured manifests directory). The Secret is now created at runtime by `03-k3s-validator-auth.sh` and consumed by the attestation-proxy via `secretKeyRef` (`ALLOWED_VALIDATORS`), which the kubelet injects over its own host-network API client — so no in-pod secret read (and thus no `secret-reader` RBAC or `wait-for-credentials` init container) is needed. Socket-readiness is gated separately by the `wait-for-attestation-socket` init container.
- `system-manager.env.j2`: removed `ALLOWED_VALIDATORS` (now in unmeasured `validator-auth.env`). `IMAGE_PULL_ALLOWED_REGISTRIES` updated to use static `localregistry.chutes.ai` hostname. `system-manager.env` is now fully deterministic at build time and safe to include in RTMR3 measurement.
- `tdx-measure-miner.conf`: added three-tier RTMR3 measurement expansion — Tier 1 (custom binaries in `/usr/local/{bin,sbin}`), Tier 2 (code injection config paths), Tier 3 (system binaries in `/usr/bin`, `/usr/sbin`, and custom shared libs in `/usr/local/lib`). Also added service configs, AppArmor profiles, and systemd units not previously measured.
- `tdx-measure-miner.conf`: removed `/etc/rancher/k3s/registries.yaml` (runtime-modified by `process-config.py`, persists across reboots; security properties independently measured through other files).
- `pods.rego`: added `MAC_ADMIN` and `MAC_OVERRIDE` to `dangerous_capabilities` to prevent containers from modifying AppArmor profiles.
- `ansible/guest/roles/luks/tasks/luks_encrypt.yml`: added `type: luks2` to the LUKS container creation task (previously relied on cryptsetup default); added first-boot LUKS2 token task (`chutes-first-boot`, id 15) after container creation; added task to copy shared `luks-helpers` script into the initramfs.
- `ansible/guest/roles/luks/files/initramfs/fetch_key_and_unlock`: updated boot attestation POST body to include `first_boot` flag; added slot enumeration and `luksKillSlot`-based cleanup after successful rotation confirm; rotation confirm failure now rolls back cleanly and powers off; any key slot cleanup failure powers off rather than proceeding with stale slots.
- Cosign public keys (`chutes.pub`, `dockerhub.pub`) and the Helm PGP keyring (`helm-pubkey.gpg`) are no longer baked into the VM image. They are now fetched dynamically at boot from `VALIDATOR_BASE_URL/servers/signing-keys`, verified against an attested root PGP key, and written to `/run/chutes/signing-keys/` (ephemeral tmpfs). Key rotation no longer requires an image rebuild or RTMR3 change.
- New `signing-keys` Ansible role installs the root PGP public key to `/etc/chutes/root-signing-key.gpg` (measured in RTMR3), deploys `signing-keys.conf` with the API URL, and installs the `fetch-signing-keys` initramfs init-bottom script and its hook.
- `admission-controller.env` and `cosign-registries.json` updated to reference `/run/chutes/signing-keys/cosign/` paths.
- Helm chart provenance verification (`04-helm-chart-upgrade.sh`) updated to read keyring from `/run/chutes/signing-keys/helm-pubkey.gpg`.
- Build-time Helm keyring is now fetched from the signing-keys API and PGP-verified on the build host (same trust chain as boot-time fetch). The key is written to `/tmp/` for the `helm upgrade --install` call and deleted immediately after. No leaf key files (`helm-pubkey.gpg`, `chutes.pub`, `dockerhub.pub`) need to be distributed to build machines — only the root PGP public key is required.
- `/etc/admission-controller/cosign` removed from RTMR3 measurement path list (`tdx-measure-miner.conf`). Trust in cosign keys is now delegated to the PGP chain rooted at the measured `/etc/chutes/root-signing-key.gpg`.
- `fetch_key_and_unlock` (initramfs init-premount): the boot nonce endpoint (`/servers/nonce`) is
  now fetched via the mTLS proxy (`TDX_BASE_URL`) instead of the regular TLS API
  (`VALIDATOR_BASE_URL`), matching the API-side change that validates the miner cert during nonce
  issuance.
- `fetch_key_and_unlock`: the nonce request now includes the miner hotkey as the `miner_hotkey`
  query parameter (`?miner_hotkey=<hotkey>`), binding the nonce to the requesting miner. The API
  enforces that the same hotkey appears in the subsequent boot attestation POST body; nonces issued
  without a hotkey are rejected by the server as legacy.
- All boot-sensitive initramfs API calls now go through the mTLS proxy (`TDX_BASE_URL`). The LUKS
  root-rotation confirm (`fetch_key_and_unlock`) and storage/cache rotation confirm
  (`setup_storage`) previously used the regular TLS API; both now use `TDX_BASE_URL` with the
  ephemeral client certificate. In `setup_storage` the mTLS cert deletion is deferred from
  `post_sync_keys` to `confirm_rotation` so the cert is available for the confirm call; it is also
  cleaned up in `clear_sensitive_data` as a safety net for boots where confirm is skipped.
  Exception: `fetch-signing-keys` continues to use `VALIDATOR_BASE_URL` — the signing-keys
  endpoint is intentionally public and does not require mTLS.
- `VALIDATOR_BASE_URL` is no longer required or validated by `fetch_key_and_unlock`. It remains in
  `tdx-luks.conf` for `fetch-signing-keys` (signing keys bundle fetch) and post-boot services
  (system-manager).
- Attestation proxy init container migrated from `bitnami/kubectl:latest` (unsigned, unpinned) to `parachutes/kubectl` (cosign-signed with `dockerhub.pub`). Removed the `require_signature: false` exception for `bitnami/kubectl` from the cosign registry config and removed `bitnami` from the OPA registry allowlist.
- Private registry pull auth moves from miner-hotkey-scoped (nginx proxy
  DaemonSet on NodePort 30500 at `localregistry.chutes.ai:30500`) to per-VM mTLS
  against `registry.chutes.ai`. Only an attested VM presenting a CA-signed client
  cert can pull. Backward compatibility is DUAL-AUTH and lives server-side (the
  validator/registry): old VMs keep the legacy miner-proxy path, new VMs present
  a client cert. The guest image carries no dual-path code.
- `registries.yaml.j2`: replaced the `localregistry.chutes.ai:30500` local-proxy
  mirror with a `configs: "registry.chutes.ai"` mTLS block pointing at the
  initramfs-written tmpfs client cert/key (no insecure-registry, no NodePort).
- `proxy-manifests.yaml.j2`: `host-certs` hostPath moved from
  `/etc/attestation-service/certs` to `/run/chutes/proxy-tls`; added the
  attestation-proxy AppArmor annotation.
- `cosign-registries.json.j2`, `opa-config-data.json.j2`, admission
  `allowed_registries`, and system-manager `IMAGE_PULL_ALLOWED_REGISTRIES`
  updated from `localregistry.chutes.ai:30500` to `registry.chutes.ai`. Removed
  the `allow_http` / `allow_insecure` cosign flags now that pulls use real TLS.
- `configure-cosign.yml`: removed the `127.0.0.1 localregistry.chutes.ai`
  `/etc/hosts` alias and the `insecure-registries` Docker daemon config that
  supported the old local proxy.
- The per-boot VM root CA is now generated up front in `fetch_key_and_unlock` (init-premount) and used as the VM's single mTLS client identity for every boot API call (`GET /nonce`, `POST /boot/attestation`, root `POST /luks/confirm`, and the runtime storage attestation). This replaces the throwaway self-signed client cert (`CN=tdx-vm-<ts>`) that was previously minted for the boot/luks calls.
- `setup_storage` now calls the new `POST /servers/{vm}/provision` and `POST /servers/{vm}/provision/confirm` endpoints (replacing `/luks/attest` and the storage `/luks/confirm`). The provision quote binds `SHA256(CA pubkey)` after RTMR3 is extended, so the validator records the VM root CA implicitly from that RTMR3-attested call — no separate registration round-trip.
- VM root CA and both leaf certs (attestation-proxy server cert, registry mTLS client cert) now use a 365-day validity instead of 1 day, so long-running VMs (which reboot only on image updates) do not hit cert expiry mid-run. Per-boot rotation is unchanged — all certs are still regenerated fresh on every boot and live in tmpfs only.
- Signing-keys bundle verification switched from detached OpenPGP (`gpgv`) to
  raw RSA (PKCS#1 v1.5, SHA-256). The `fetch-signing-keys` initramfs script and
  the build-time Helm-key verification in the `chutes-gpu` role now verify each
  key's signature over its raw (base64-decoded) bytes with
  `openssl dgst -sha256 -verify`. The trust chain (RTMR1 + RTMR3 attest the
  baked-in root key → root key verifies the signature → signature authenticates
  the leaf key), the JSON bundle shape, the `/run/chutes/signing-keys/` output
  paths, and the fail-closed behavior are unchanged. `helm-pubkey.gpg` stays a
  byte-identical OpenPGP key file for Helm; only the signature over it changed.
- The root trust anchor is now the RSA public key
  `/etc/chutes/root-signing-key.pem`, replacing `root-signing-key.gpg`. It is
  baked into the same measured locations (initramfs → RTMR1, `/etc/chutes/` →
  RTMR3), so tampering still changes the measurement.
- **CVM mTLS client cert CN generalized.** The per-boot mTLS client leaf minted by the vm-tls
  initramfs `setup_vm_tls` script now uses a generic subject (`CN=sek8s-cvm-mtls-client`) instead of
  `sek8s-vm-registry-client`. That leaf is the shared identity for *all* CVM mTLS (registry pulls,
  the log shipper, …), not registry-specific, so the old name was misleading. Identity is **not**
  carried in the CN — the validator resolves `(miner_hotkey, vm_name)` by verifying the leaf against
  the registered per-boot VM CA — so the CN is intentionally generic, not per-VM. Edits initramfs →
  shifts **RTMR2**; regenerate measurement baselines before rollout.
- The `luks` role now runs for **all** guest images and gates internally on the build type:
  prod encrypts the root filesystem and installs the fail-closed initramfs; debug installs
  the fail-open RC initramfs and performs no encryption. Prod and debug carry distinct
  initramfs measurements.
- CVM mTLS operations now use the `cvm.chutes.ai` domain.
- The compute phase now aggregates every register into a single
  `measurements/<version>/measurements.yaml` (teeMeasurements-shaped, ready to merge into
  chutes-ops values) instead of scattered per-register files; the raw registers are carried
  as in-play facts, and per-topology hardware entries are named from each topology
  fingerprint (computed, not hand-curated). A single `compute-measurements` tag runs the
  whole phase (gather → compute → aggregate); a `build` tag runs the image-production plays.
- The attestation proxy's init container now runs a cosign-signed `parachutes/busybox`
  image (verified with `dockerhub.pub`) so it passes the admission controller instead of
  being rejected as an unsigned image.
- **Host-instance facts moved from `GpuProfile` into the topology fingerprint**, which is
  now `TopologyFingerprint(cpu: CpuTopology, mem_gb: int, gpu: GpuTopology)` — the three
  host axes that move RTMR0. `CpuTopology` carries the guest `-smp` (vcpus + sockets) and
  CPU identity (vendor + Processor ID); `mem_gb` is guest RAM; `NumaTopology`/`FlatTopology`
  carry only the device layout. These are derived from the LIVE host at detection (`vcpus =
  host_cpus − host_reserved_cpus`; mem via a per-profile `guest_mem_gb` rule; CPU via
  `/proc/cpuinfo`), and the known values live in `gpu/known_topologies.py` so profiles just
  import them. A `GpuProfile` now holds only
  GPU-model policy plus `host_reserved_cpus` / `guest_mem_gb`. Consequently **`B200Profile`
  and `B200Xeon6Profile` collapse into one `B200Profile`** — the 192-CPU Xeon and 288-CPU
  Xeon 6 hosts are two fingerprints, not two profiles — and an off-nominal host (e.g. a
  192-CPU H200) now derives its own fingerprint/measurement instead of being pinned to the
  nominal one. Published measurement names gain the host shape, e.g.
  `8xb200 [10.2.1, numa-176c-1944g]`.
- `compute-rtmr0` no longer requires a baseline CCEL; it runs the fork to self-generate
  RTMR0 directly. `generate_measurements.py generate` drops the CCEL splice and folds the
  fork's own rtmr0; `--baseline` is now an accepted-but-ignored deprecated flag.
- `discover-profile.sh` additionally reports the host CPU identity (`cpu_vendor`,
  `cpu_processor_id`), computed host-side with no TDX and no guest capture — the Processor
  ID is CPUID leaf-1 (EAX from family/model/stepping, EDX = the TDX Module's fixed leaf-1
  baseline). These are declared once per host class in a profile's fingerprint; a
  fingerprint with `cpu_processor_id=None` stays launch-gated but refuses offline generation
  rather than silently emitting a measurement for the generating host's CPU.
- **Boot attestation failures now surface the API's reason.** The initramfs LUKS client
  (`attest-common`, `setup_storage`) previously logged only a generic string and the HTTP
  status (e.g. `Authentication failed (HTTP 403)`) when the nonce fetch, attestation POST, or
  rotation confirm failed. It now reads the response body for a `detail` / `message` / `error`
  field (FastAPI's `detail` first) and appends it — single-lined and capped at 300 chars so a
  body can't mangle the console — so a miner sees the actual cause. The 401/403 case on the
  attestation POST is relabeled `Attestation rejected` (it is a measurement verdict, not an
  auth failure). Falls back to the prior generic string when the body carries no message.
- **The guest-image build's measurement step now sources known host classes from the API.**
  `chutes-cvm measurements generate` reads the published host profiles (and their fingerprints)
  from the control plane instead of an in-repo baseline registry, so the build host must reach the
  API. The `chutes-miner-vm` build passes `--api-base` (var `measurements_api_base`, default
  `https://api.chutes.ai`); override it for an isolated build environment. The GPU-VM build's
  `measurements generate --register rtmr3` step is unaffected (RTMR3 is image-only, no API call).
- OPA per-decision logging is now off by default. `opa-config.yaml` hardcoded
  `decision_logs.console: true`, which wrote the full AdmissionReview input (complete pod specs) to the
  journal for every admitted object — high-volume noise that evicted boot/attestation history from the
  journal window, and tenant workload detail in a log the miner can read over the status API. The config
  and unit are now templated, so the existing `opa_decision_logs` and `opa_log_level` variables are live
  rather than dead; debug builds can opt back in with `-e opa_decision_logs=true`.
- **The `luks` guest-build role is now `prepare-boot-image`.** It always did more than LUKS —
  encryption/debug-init, mount-config rewrite, boot + attestation initramfs scripts, the RTMR3
  canonical manifest, and the final measured initramfs — and the RTMR3 manifest generation moved
  into it (it can't be separated from building the post-encryption initramfs). Operators selecting
  this stage by tag now use `--tags prepare-boot-image` instead of `--tags luks`.
- `system-manager`'s uid/gid are pinned to the literal `10150` instead of
  `{{ system_manager_uid | default(10150) }}`. Nothing ever defined those variables, and
  `setup-cache.sh` now chowns the XDG cache dir numerically, so the value must not vary.
- The RTMR3 manifest generator pins `LC_ALL=C` when sorting directory contents. `sort` is
  locale-sensitive, so collation differences between build hosts would reorder the manifest,
  changing its bytes and the initramfs that embeds it — moving RTMR2 with no content change.
- Admission control now restricts which container may mount the shared cache root. The
  `/var/snap/cache` hostPath volume exists so the cache-cleaner init container can scan the tree
  for eviction; because volumes are pod-scoped, any other container in the same pod could mount it
  too. Only the cache-cleaner init container may now do so, matched on the same container name and
  signed image that already gate its root privilege. Containers keep unrestricted access to their
  own per-chute cache directory.
- Container capability admission is now an allowlist instead of a denylist. Only `IPC_LOCK` and
  `NET_BIND_SERVICE` may be added; every other capability is rejected, including the literal
  `ALL` and any spelling variant (`CAP_` prefix, lowercase). Previously the rule matched against
  a fixed list of eight names, so capabilities outside that list were admitted.
- Chute pods may no longer set container lifecycle hooks (`postStart`/`preStop`). Hooks take
  arbitrary arguments and run as a separate process, so they bypassed the rule that restricts
  containers to their signed image's entrypoint. Applies to all containers, init containers and
  ephemeral containers across Pod, Deployment, StatefulSet, DaemonSet, ReplicaSet, Job and
  CronJob. No existing chute spec uses lifecycle hooks; exec probes are unaffected.
- Chute pod probes that use `exec` must now be a plain localhost `curl`. The port and path stay
  free so the health endpoint can change without a policy change, but the command is pinned to
  `/bin/sh -c` with an anchored form, an explicit curl flag set, and a `127.0.0.1` target, so a
  probe cannot carry additional shell commands or reach off the pod. `httpGet` and `tcpSocket`
  probes are unaffected.
- Admission control can now bind a chute pod's per-chute cache directory to the chute identified in
  its launch token. The token's signature is verified in policy, and the mount must match the
  `chute_id` it carries, so the directory a pod may open is no longer determined by a value the
  operator writes. The check activates once the launch-config public key is provisioned into the
  admission controller's config data; it is inactive until then.
- The environment-variable allowlist now applies to init containers and ephemeral containers, not
  only to a pod's main containers. Previously those were unchecked, so an init container could
  carry any variable — including ones explicitly forbidden elsewhere. The cache-cleaner init
  container's own variables were added to the allowlist as part of this.
- Chute workloads may no longer declare `projected` volumes. A projected volume can carry a
  `serviceAccountToken` source, which is honoured regardless of `automountServiceAccountToken:
  false`, so chute code could obtain a Kubernetes API token. Other pods in the namespace are
  unaffected — the cluster's own cleanup job legitimately uses one.
- Chute workloads may no longer select a service account. Previously nothing restricted
  `serviceAccountName`, so a chute could run as an account with broader namespace permissions.
  Chutes now run as the unprivileged default account, matching what they were already deployed
  with. Other pods in the namespace are unaffected.
- Chute workloads must now declare a container named `chute` and a non-empty
  `chutes/config-id` label. The in-guest log shipper finds a chute pod by that label and
  reads only that container, so a pod spec missing either was captured by nothing —
  and because the pod spec is authored outside the guest, that was a way to opt out of
  log capture entirely. Nothing else consulted either value, so neither omission was
  visible before. Real chute specs already set both.
- `/etc/chute-log-shipper` is now covered by the RTMR3 measurement. It holds the validator
  URL logs are sent to and the settings that decide which pods are captured, and it was the
  only sek8s service configuration left out — so an edit to it was the one that would not
  have shown up in the measurement.
- `/usr/lib` is now covered by the RTMR3 measurement on both images. The measured set
  previously included the system binaries but not the shared libraries those binaries load
  — half the executable surface, and the one the confined services are granted read and
  execute access to. It also brings the kernel modules on disk into the measurement, which
  the boot-time measurement did not reach. Costs roughly ten seconds of boot.
- Chute workloads may no longer set container `args`. Overriding a container's command was
  already blocked, but Kubernetes offers two ways to shape what a container runs: with the
  command omitted, `args` replaces the image's own default and is handed to its entrypoint.
  Restricting one and not the other enforced half the guarantee. Real chute specs set no args
  at all: the init container runs its image entrypoint configured by environment variables,
  and the chute container uses the sanctioned command form, which already carries the
  arguments it needs.
  No image shipped today acts on such arguments, so nothing was exploitable; the rule closes
  the asymmetry so a future image that does act on them cannot slip through unnoticed.
  Applies to main, init and ephemeral containers; other pods in the namespace are unaffected.
- Pinned guest HWE kernel bumped from `6.17.0-35.35~24.04.1` to `7.0.0-31.31~24.04.1`. Moves
  the RTMR/measurement baseline, so expected measurements must be regenerated.
  The pin is deliberate — it keeps the guest kernel, and so the measurement baseline,
  reproducible across rebuilds — but noble-updates and noble-security carry only the newest
  HWE ABI, so the old version stopped resolving and the build failed outright at "Install HWE
  kernel and headers (pinned)". The new version is the current archive kernel and ships from
  noble-security. Guest RTMR measurements change accordingly.
- The boot-time RTMR3 phase extends the register **once** instead of once per measured file,
  matching the new `SHA384(0^48 || SHA384(hash-list))` definition. **Published RTMR3
  measurements must be regenerated.**
- `chutes.rego` now documents why its rules are namespace-scoped. Admission policy is two
  tier: container-escape primitives (`pods.rego`, `volumes.rego` — privileged, host
  namespaces, dangerous capabilities, hostPath, forbidden env) are enforced in **every**
  namespace, while the chute workload-shape rules in `chutes.rego` (non-root, registry
  allowlist, `chutes/config-id` label, container named `chute`, `chutes run` command) are
  gated on `namespace == "chutes"` by design. Outside that namespace the boundary is RBAC,
  not admission — the miner's ClusterRole is get/list/watch only. Without this stated, a
  reviewer noticing that `runAsUser: 0` is admitted in e.g. `monitoring` could "fix" it by
  dropping the namespace guard and reject our own system workloads.
  **No rule changed, but `/etc/opa/policies` is measured into RTMR3, so this comment moves
  the measurement.** Regenerate expected-measurement baselines before rollout.
- The guest venv is now byte-reproducible, which is what made measuring it possible. Three inputs
  were unpinned:
  - **Dependency versions.** `poetry.lock` was copied into the build and never used — the install
    resolved from `pyproject.toml` caret ranges, so the measurement was a function of what the
    index served on build day. `scripts/generate_guest_requirements.py` now derives an exact,
    hash-pinned requirements file from the lock (`make guest-requirements`), and the guest installs
    it with `--require-hashes`, so a substituted artifact fails the build instead of silently
    moving RTMR3. Only the guest packages' transitive closure is emitted, computed rather than
    assumed so the guest cannot inherit a dependency added for another workspace package.
  - **Build tooling.** `pip`, `setuptools` and `wheel` were installed `state: latest`. `pip` and
    `poetry-core` are now pinned explicitly; `setuptools` and `wheel` come from the lock. The
    editable installs use `--no-build-isolation` so the build backend is the pinned `poetry-core`
    rather than an unpinned copy fetched at build time.
    `poetry-core` is pinned to one version across every `[build-system] requires` in the repo,
    and the guest install matches it. A build backend is not a locked dependency, so pip's build
    isolation fetched whichever version was current on build day and stamped it into
    `dist-info/WHEEL` — a venv could end up holding artifacts from two different backends
    (`sek8s` built by 2.4.1 next to `sek8s-common` built by 2.3.2), which lands directly in the
    measured bytes.
  - **Bytecode.** `.pyc` files embed the source mtime in their PEP 552 header under the default
    timestamp invalidation, so identical sources produced different bytes. They are now compiled in
    one pass with `--invalidation-mode unchecked-hash`, which embeds no mtime. That mode also means
    Python never revalidates a `.pyc` against its `.py`, so nothing rewrites them at runtime and the
    measurement survives a reboot — and the `.pyc`, not the `.py`, is what executes.
  Verified by building the full recipe twice in `ubuntu:24.04` at the guest's real paths, separated
  in time: 9,558 byte-identical files.
- `base-image.yml`'s header no longer claims a third party can rebuild the layer and compare hashes.
  Rebuilding reproduces the layer's **contents**, not the qcow2 bytes: the format allocates clusters
  in write order, so two builds of the same packages differ in the container while agreeing on the
  files. Measured across an Intel and an AMD host — 201,694 filesystem entries, 28 differing, all
  build-time ephemera, and an identical package set at identical versions. `base_image_sha256`
  proves a consumer received our artifact; the test of a correct rebuild is the guest measurements,
  not the layer hash. `docs/reproducing-measurements.md` says the same, so nobody reports a hash
  mismatch as a bug.

### Fixed
Both failures were invisible on debug images, which load the sek8s profiles in complain mode.
- The initramfs is packed reproducibly, which was the last source of RTMR2 drift. Even with
  byte-identical content, two builds produced different archive bytes: `mkinitramfs` stages files
  with `cp -pP`, so every cpio member carries its source mtime, and those vary per build.
  Confirmed by extracting two builds' initramfs images — no differing files, no size differences,
  different hashes.
  `SOURCE_DATE_EPOCH` is now exported for `update-initramfs`. `mkinitramfs` itself never mentions
  the variable, which is misleading: it builds a sorted manifest (`LC_ALL=C sort | uniq`, so member
  ordering was already deterministic) and hands it to `3cpio --create`, and `3cpio` is what reads
  `SOURCE_DATE_EPOCH` to fix member mtimes. The `amd64_microcode` hook drives it the same way.
- The initramfs hook now stages every binary its boot scripts use. `fetch_key` copied `curl`, `jq`,
  `openssl` and friends but not `head`, `tr`, `cut`, `sed`, `awk` or `wc` — those were present only
  because an unrelated package hook happened to stage them. Removing the unused `overlayroot` hook
  took them away, and the guest failed to boot with
  `fetch_key_and_unlock: line 153: head: not found`, aborting the LUKS unlock. Ubuntu initramfs
  ships klibc-utils rather than busybox, which provides none of them.
  A build-time check now lists the produced initramfs and fails the build if any required binary is
  absent, so this class of breakage surfaces at build time instead of at boot.
- Cache setup no longer fails to boot when the model cache contains a directory it cannot read.
  The recursive ownership pass ran before the mode repair and the service is configured to power
  the VM off on failure, so a workload leaving an unreadable directory in the cache prevented the
  VM from starting again. Directory modes are now repaired before ownership is changed, so the
  walk can descend regardless of what a workload left behind.
- The RTMR3 measurement now has a single implementation. Four separate pieces of code decided
  which files RTMR3 covers, in what order, and how each is hashed — the initramfs measurer, the
  build-time manifest generator, `rtmr3-verify`, and the host-side measurement predictor — kept in
  step by a comment asking maintainers to update them together. They had drifted apart in four
  ways: only some stripped inline comments and trailing whitespace from `tdx-measure.conf`; a conf
  entry that was itself a symlink was measured by two of them and skipped by the other two (and for
  a symlinked directory the boot measurer silently covered *nothing* while the verifier expected
  the whole tree); the boot-time sort was not pinned to `LC_ALL=C`, so a locale could reorder the
  extend chain; and the build manifest hashed with `sha384sum FILE`, which prefixes its output with
  a backslash for systemd's `\x2d`-escaped unit names, so such a file could never match the hash
  computed at boot and would have powered the VM off on every boot. All four now run one
  `tdx-measure` script, which also refuses a symlinked conf entry outright rather than resolving it
  differently in different places. Measured values are unchanged for the current path list.
- Fixed a trap in the measured-file list: a directory and a file beneath it could both be
  listed, and those files were then measured twice. Nothing was left uncovered, but the
  measurement depended on that redundancy — removing an entry that looked superfluous would
  have changed the measurement, and a mismatch powers the machine off, so a tidy-up would
  have stopped every VM booting and looked like tampering. Each file is now measured once
  however the list names it.
- Cluster-init secrets are now staged root-only. Three secrets are copied into a temporary
  directory for the one boot step that needs each, then removed — but they were copied
  world-readable into a world-traversable directory, widening files that are otherwise
  owner-only for as long as that step ran. Every step already runs as root, so nothing
  needed the wider access.
- The two units that fix up permissions under `/run/chutes` now run their tools directly
  instead of through `/bin/sh`. A shell there auto-attaches the AppArmor profile written for
  stray and escaped shells, which denies reading that directory, so any recursive walk failed
  unless the unit happened to run before AppArmor loaded. `registry-tls-config` was not
  failing — all its arguments are named paths — but the trap is removed so a future recursive
  change cannot hit it, where the group it sets is load-bearing.
- The guest image build no longer aborts at "Configure libvirt to enable dynamic ownership"
  with `The requested handler 'restart libvirtd' was not found`. The handler that restarts
  libvirt was written as a named block, and a block in a handlers file is not notifiable by
  name — so the very first build task that touched libvirt config failed the run outright. It
  is now two handlers sharing a `listen` topic, which keeps the existing modular-libvirt
  (`virtqemud`) first, monolithic (`libvirtd`) fallback behaviour.
- Boot-time RTMR3 verification was O(n²) and made the measurement phase unusable once
  `/usr/lib` was measured. Each of the 41,106 files spawned its own `awk` that rescanned the
  whole expected-hashes manifest, so per-file cost grew from 5ms to 20ms over the first 3,600
  files and the phase projected to roughly 67 minutes. The manifest is now read once into
  memory and the hash list streamed past it in a single pass. Both formats carry the 96-char
  hash at a fixed end of the line, so paths containing spaces are matched by offset rather than
  by field splitting.
- Debug images are now reproducible: the root password hash used a random
  `password_hash()` salt, so `/etc/shadow` differed on every build and drifted RTMR3.
- The `lock-accounts` sweep now fails the build instead of the VM when a service account is
  missing from `lock_accounts_preserve`. `userdel --remove` deletes the account's home, and
  sek8s service accounts are homed at `/opt/sek8s`, so an omission silently wiped `src/` and
  the venv at build time and surfaced only as `203/EXEC` on every service at boot. A pre-sweep
  check refuses to delete any `uid >= 1000` account homed outside `/home`, naming it, and a
  post-sweep check asserts the application tree still exists.
- **The guest image is now byte-reproducible: two `NO_CACHE` builds produce identical
  MRTD/RTMR1/RTMR2/RTMR3.** It was not before, and had not been for a long time — several of the
  causes below sit in paths measured since well before the RTMR3 path list was expanded. Because
  the RTMR3 expected-hashes manifest is baked into the initramfs, RTMR3 drift drags RTMR2 with it,
  so both registers moved on every rebuild. Two rounds of work were needed: the first pinned the
  values the build itself generated, the second the inputs it pulled in. Both were found the same
  way — by diffing `/etc/tdx-rtmr3-expected-hashes` between two builds, which names every measured
  file whose hash changed.
  - **Base image was verified but not pinned.** `releases/<ver>/release/` is a rolling path
    Canonical repoints at each respin, and the checksum was fetched from that same rolling path —
    which proves integrity ("we got what is served now") but not reproducibility. `/usr/lib`,
    `/usr/bin` and `/usr/sbin` are ~80% of the ~49,600 measured files and come overwhelmingly from
    the base image, so a respin moved 263 files under `/usr/lib/firmware` alone. Now pinned via
    `base_image_url` + `base_image_sha256`, with the hash as the source of truth so a dated
    Canonical respin, an R2 mirror, or a local path are interchangeable.
  - **`/etc/shadow` carried the build date.** Field 3 is days-since-epoch of the last password
    change, stamped on every system account a package install creates (`usbmux`, `dnsmasq`,
    `redis`, `nvidia-persistenced`), so builds on different days differed. Now normalized to a
    constant immediately before the manifest is generated. Distinct from the root password hash,
    whose salt was already pinned — this is the date column, not the hash.
  - **SSH host keys are regenerated per build.** Production deletes them during cleanup (sshd is
    removed there), so measuring `/etc/ssh` as a directory is stable there — and directory coverage
    catches anything unexpected appearing in it, so production keeps it. Debug keeps sshd, so the
    keys stay and moved RTMR3 on every rebuild; debug builds now narrow that one entry to the SSH
    *policy* files. Host keys are server identity, not access policy. Deleting them in debug instead
    is not an option: sshd will not start without them, and regenerating at boot drifts RTMR3 on the
    second boot — `RTMR3_VERIFY_DEBUG_MODE` downgrades the local poweroff to a warning, but the
    validator still rejects a VM whose RTMR3 does not match its registered value.
  - **DKMS signed each kernel module with a per-build Machine Owner Key.** `shim-signed` generates
    `/var/lib/shim-signed/mok/MOK.priv` randomly on first use, so all 20 `nvidia*.ko.zst` across
    two kernels differed every build. Signing is now disabled (`try_sign_modules="false"`, written
    before the driver install so no signed module is ever produced). The signatures verified
    nothing: the guest direct-boots with no Secure Boot chain and no `module.sig_enforce`. RTMR3
    measuring the modules is strictly stronger than a signature from a key regenerated per build
    and trusted by nobody, and this stops baking a throwaway private key into every image.
  - **LUKS container UUID** — random per `luksFormat`, and written into `cryptroot/crypttab`
    inside the initramfs. Now derived from version + build type via `to_uuid` and applied with
    `cryptsetup luksUUID`, with an assertion that the pin took. (`community.crypto.luks_device`'s
    `uuid:` parameter cannot do this — it is a selector for *finding* a container, ignored
    entirely when `device:` is given, so setting it fails silently.)
  - **ext4 root filesystem UUID** — random per `mkfs.ext4`, and written into the kernel cmdline as
    `root=UUID=` by `stage-boot-artifacts`. Pinned the same way.
  - **`k3s-install.sh`** — fetched unpinned from `get.k3s.io` into `/usr/local/bin`, which is
    measured wholesale, and never used again after install. Removed once k3s is installed, so
    image measurements no longer depend on what upstream happened to serve at build time. The k3s
    binary itself stays version-pinned via `INSTALL_K3S_VERSION`.
  - **`overlayroot` and `mdadm` initramfs hooks** — both unused cloud-image features that wrote
    per-build data into the initramfs: `overlayroot` a fresh `/.random-seed`, `mdadm` a generation
    timestamp in `mdadm.conf`. Their hooks are now removed before the final `update-initramfs`.
    RAID is a host concern here (`ansible/host/playbooks/storage-setup.yml` builds `md0`); the
    guest is handed individual virtio-blk devices. Removing the hooks rather than the packages
    avoids dependency risk and is durable, since no apt operation follows in the build.
  Neither pinned UUID is secret: the LUKS key is rotated on first boot and the base image is copied
  per VM. Deriving both from version and build type keeps them stable across rebuilds, distinct per
  version, and never shared between a debug and a production image.
- **Production images shipped the build host's SSH public key.** `run-vm` authorises the build
  host's key as root so Ansible can reach the build VM, and nothing removed it: `remove-ssh` deletes
  the sshd packages but not the keys, and `lock-accounts` sweeps only uid >= 1000 homed under
  `/home`, so `/root` is excluded by design. `/root/.ssh/authorized_keys` is measured into RTMR3, so
  every published measurement was specific to the machine that built it — two builds of identical
  source on different hosts agreed on 49,366 of 49,367 measured files and disagreed on exactly that
  one, which by itself made the measurements irreproducible by anyone else. `remove-ssh` now purges
  `authorized_keys` for every account in `/etc/passwd` plus a filesystem-wide sweep (the file is
  relocatable via `AuthorizedKeysFile`), and asserts none survive. Also removes a standing root
  authorisation for the build host from every shipped image.
- **Checkpoint capture lost the guest's last writes.** `virsh suspend` pauses vCPUs but does not
  flush the guest page cache, so writes from the seconds before it never reached the virtual disk
  and were absent from the copied image — silently, since the tasks that made them reported
  `changed`. `save-checkpoint` now syncs inside the guest before suspending. The final guest image
  was never affected (it is captured from a graceful `virsh shutdown`), but every cached
  `*-gpu.qcow2` was exposed, and a build resuming from such a checkpoint carries the loss forward.
  - The base image capture is now terminal rather than a checkpoint: nothing uses that VM
    afterwards, so it is shut down cleanly and then copied, giving a properly unmounted filesystem
    instead of a crash-consistent one, and no build VM left running after the playbook ends.
  - The lost write that exposed this was `cloud-init clean`, which meant the published base image
    retained `/var/lib/cloud` — including the build host's cloud-config and SSH public key. That is
    stale state in a public artifact, and being build-host-specific it would have prevented anyone
    else reproducing the layer's bytes.
- `nvidia-lkca.conf` is written unconditionally. The guard was `when: not stat.exists`, which tests
  existence rather than content, so a zero-byte file left by earlier build state satisfied it and
  the real content was never written — leaving ECDSA/ECDH not preloaded before `nvidia.ko`. A
  cached build shipped exactly that (its hash was the SHA-384 of the empty string). `copy` with
  inline content is already idempotent, so the guard only ever suppressed repair.
- The base image shipped the SSH public key of whichever host built it. `remove-ssh` purges
  `authorized_keys` in the guest build, but never runs in `base-image.yml`, so the key cloud-init
  seeded into the build VM stayed in the published layer. Deleting it is safe: `run-vm` writes fresh
  user-data and mints a new seed ISO on every boot, and the `cloud-init clean` immediately before
  means cloud-init re-provisions from that seed, so the consumer's own key is installed at boot and
  this copy was only a stale leftover. `base-image.yml` now purges `authorized_keys` for every
  account and asserts none survive, as `remove-ssh` does.

- `base-image.yml` no longer honours a cached build disk. `run-vm` only copies the prepared image
  over `/var/lib/libvirt/images/tdx-guest.qcow2` when the file is missing or `NO_CACHE=true`, so a
  leftover disk plus a forgotten flag meant the build booted whatever a previous run left behind and
  captured that as the layer — observed producing a base image containing `cuda-toolkit`, from a
  half-finished guest build, caught only because it was 3x the expected size. The playbook now sets
  `no_cache` itself: its output is a published artifact others pin by hash, and its inputs are
  hash-pinned, so a re-fetch costs time and never correctness.

### Removed
- Hard-coded validator SS58 (`5Dt7HZ7Zpw4DppPxFM7Ke3Cm7sDAWhsZXmM5ZAmE7dSVJbcQ`) removed from all Ansible role defaults (`common`, `admission-controller`, `attestation-service`, `system-manager`) and inventory files (`ansible/guest/inventory.yml`, `local/inventory.prod.yml`). The `validator` Ansible variable is no longer used anywhere in the guest image build.
- `cosign_chutes_public_key_path`, `cosign_dockerhub_public_key_path`, and `helm_chart_public_key_path` inventory variables removed. Build machines now only require the root PGP public key (`root_signing_key_path`).
- `setup-tls-certs.sh` userspace proxy-cert generator and its wiring in
  `attestation-service-init.service` / `install-attestation-init-service.yml`.
  The proxy server cert is now minted in the initramfs by `setup_vm_tls`.
- `guest-tools/scripts/extract-acpi.sh` — dead: the old host-side ACPI dump that had to
  be hand-synced with the launcher. Superseded by offline generation that shares the
  launcher's exact `QemuCommand` and generates ACPI via `tdx-measure --create-acpi-tables`.
- `guest-tools/scripts/run-image.sh` — dead, unreferenced libvirt/VNC/cloud-init test-boot
  script predating the current `run-td` flow.
- `guest-tools/README.md` — the old manual step-by-step measurement guide, superseded by
  build-integrated `compute-rtmrs` + the `guest-tools/measurement/` tooling; the concepts
  now live in `docs/specs/tdx-measurement-verification.md`.
- `setup_vm_tls` no longer generates or registers the VM root CA. It now only signs the leaf certs from the CA generated in init-premount and deletes `ca.key` before `pivot_root`. The dedicated `PUT /servers/{vm}/vm-root-ca` registration call (and its nonce-less quote) is gone.
- Retired the userspace debug k3s secrets-encryption path (build-time static key baked at
  `/etc/chutes` + k3s systemd drop-in). Debug now writes the k3s EncryptionConfiguration from
  initramfs like prod (from a static well-known key), so debug and prod share the boot flow.
- Dropped references to a `k3s-agent` service that the guest never runs. Seven units ordered
  themselves before it and an Ansible handler restarted it; the guest has always installed k3s in
  server mode, so systemd silently ignored the ordering and nothing ever notified the handler.
  `setup-cache.service` was the only unit whose sole ordering constraint was the dead one, and now
  orders against the real service. Also removed an unused `workers` group_vars file, which
  contained only commented-out examples and never loaded.
- Removed the boot-time unit that re-grouped the fetched signing keys, along with the
  `chutes-keys` group it populated. Those keys are public verification keys, written
  world-readable by the initramfs that fetches and signature-verifies them, so the group
  gated nothing — its only observable effect was a unit that intermittently failed. The
  admission controller reads the keys exactly as before, through the bind mount that was
  already doing the work.
- Removed an unfinished module-attestation and module-signing subsystem from the guest
  security role. Neither was ever installed — both task includes were commented out — but
  the leftovers read as live security controls, including a "reporting thresholds" block
  setting a maximum acceptable number of unsigned kernel modules. Security posture here is
  all-or-nothing and is enforced by measurement and AppArmor, so a threshold knob was
  misleading as well as unused. Twelve files, four unused variables and a README entry
  documenting a setting that configured nothing. The binary-attestation timer, which is
  installed and does run, is unaffected.
- The `copymods` and `cloud-initramfs-dyn-netconf` initramfs hooks, alongside the `overlayroot` and
  `mdadm` hooks already dropped. Both sort ahead of `rtmr3-measure` and neither is used: `copymods`
  exits early when the root already has modules for the running kernel, and guest networking is
  static. Removed as unused mount and write primitives in the measured boot path rather than as
  exposures — both read only RTMR2-covered inputs.
- `/etc/overlayroot.local.conf`. No package in the archive ships it; the Ubuntu cloud image creates
  it setting `overlayroot_cfgdisk=LABEL=OROOTCFG`. Config precedence in overlayroot's `init-bottom`
  script is `20-root-config` < `30-root-local-config` < `80-cfgdisk`, so that setting lets a config
  disk the host attaches outrank both on-root configs — reaching the overlay without the kernel
  cmdline (measured into RTMR2) or the LUKS root. Removing the hook already closed the path; this
  disarms the config so a future initramfs regeneration cannot re-arm it.
  `/etc/overlayroot.conf` is deliberately kept: it is a dpkg conffile and is what asserts
  `overlayroot_cfgdisk="disabled"`.

### Notes
- This change alters the RTMR3 measurement baseline (new AppArmor profile, edited
  service configs) and adds an RTMR2-measured initramfs script; measurement
  re-baselining is handled at release time.
- The chutes-miner chart registry DaemonSet/Service is intentionally NOT removed
  in this change — that retirement is a later, separate step gated on full fleet
  migration.

### Security
- **RTMR3 canonical hashes now cover every measured file, including privileged ones.** The
  boot-time integrity gate (`/etc/tdx-rtmr3-expected-hashes`) is now generated over the fully
  finalized image root — while assembling the boot image, right before the final initramfs is built
  — instead
  of mid-build. Previously it was computed while later build stages could still change files, which
  forced excluding files that aren't final yet (notably `/root/.ssh`, which gates privileged
  access) from pre-verification. Those files were measured into RTMR3 but not checked against a
  build-time constant at boot, so offline tampering wasn't caught by the local power-off gate. The
  gate now hashes each measured file in its true on-disk state, so nothing is excluded and a
  tampered `/root/.ssh`, `/etc/fstab`, or verification tool aborts boot before RTMR3 is extended.
- The `overlayroot` initramfs hook is no longer shipped in the guest. Besides its per-build random
  seed, it installed an `init-bottom` script capable of mounting an overlay over the root
  filesystem, and it sorted ahead of `rtmr3-measure` — an unused root-remount mechanism in the
  measured boot path, ahead of the step that measures the root. Triggering it required either the
  `overlayroot=` kernel cmdline (measured into RTMR2, so detectable) or an edit to
  `/etc/overlayroot.conf` (behind the LUKS key, so post-attestation), but it had no reason to be
  in the boot chain.
- `99-purge-kubeconfig.sh` now purges every cluster-admin credential k3s leaves on the storage
  volume, not just `/etc/rancher/k3s/k3s.yaml`: the kubeconfig was only the entry point, while
  the client cert it embeds (`server/tls/client-admin.crt`/`.key`) and a second admin kubeconfig
  (`server/cred/admin.kubeconfig`) were left behind and are equally usable. k3s regenerates all
  of them on the next server start, and nothing that outlives init uses them, so the purge is
  invisible to runtime. Each path keeps the existing RTMR3 checkpoint semantics — still present
  after deletion means its hash is extended into RTMR3 and attestation rejects the boot.
  The CA keys are deliberately left in place: miner kubeconfigs are signed by `client-ca` via the
  CSR API and the webhooks chain to it, so rotating it breaks both across reboots. This removes a
  ready-to-use credential rather than closing the underlying exposure — `client-ca.key` remains on
  the storage volume, so offline access to that volume can still mint an admin cert.

## [1.3.1] - 2026-06-20

### Added
- `libnvidia-gpucomp` and `nvidia-persistenced` packages to guest NVIDIA driver install (required by B300 driver stack).
- `nvidia-modprobe` package to DKMS kernel module install (fixes module load on boot).
- NVIDIA apt version pin (`/etc/apt/preferences.d/nvidia-version-pin`, `Pin-Priority: 1001`) locking all `nvidia-*`/`libnvidia-*` packages to `nvidia_pkg_version` so apt cannot pull a mismatched driver build.
- New every-boot post-start step `98-clear-terminal-pods.sh` clears stale pod records, ordered just before `99-purge-kubeconfig.sh` so it still has the admin kubeconfig. For pods whose **controller** owner is a `ReplicaSet` (Deployment), `DaemonSet`, or `StatefulSet`, it deletes terminal `Failed`/`Succeeded` tombstones (graceful delete) and force-deletes (`--force --grace-period=0`) stuck `phase=Unknown` / `status.reason=NodeLost` pods the kubelet/node never confirms — so a controller-managed pod orphaned by an ungraceful reboot (e.g. an attestation-proxy DaemonSet pod) is recreated automatically instead of staying down until a manual `kubectl rollout restart`, and terminal tombstones don't accumulate across reboots. It deliberately **keeps** Job/CronJob pods (retention governed by the Job's own history limits, e.g. `failed-chute-cleanup`), operator one-shot pods not owned by those controllers (e.g. gpu-operator `nvidia-cuda-validator`), bare pods, and Running/Pending pods. Supersedes the never-shipped `05-attestation-proxy-recovery.sh`. The `terminated-pod-gc-threshold` below only caps growth and won't reap a sub-threshold handful, so this is what gives a clean slate each boot. Best-effort and always exits 0 (the post-start runner powers off the VM on any non-zero script).
- `tests/integration/test_reencrypt_secrets_k3s.py`: opt-in (`SEK8S_K3S_IT=1`) end-to-end
  test that drives the real script against a throwaway k3s, reproducing the fresh-volume
  flow (unencrypted boot with a deleted-secret tombstone, then encrypted boot) and
  asserting it finalizes. Added kine `deleted`-column tombstone regression cases to
  `tests/shell/test_reencrypt_verifier.py`.

### Changed
- System manager env: replaced `HF_HUB_DISABLE_XET=1` + `HF_HUB_ENABLE_HF_TRANSFER=1` with throttled XET tuning (`HF_XET_FIXED_DOWNLOAD_CONCURRENCY=16`, `TOKIO_WORKER_THREADS=8`). Enabling XET also requires its cache directory (`/var/snap/cache/.xdg-cache`), now created at runtime via a `system-manager.service.d/cache-volume.conf` drop-in — `ExecStartPre` uses the `+` prefix to run outside the unit sandbox so the chown to `system-manager:tdx` has `CAP_CHOWN`, and `ReadWritePaths=/var/snap/cache` is scoped to the drop-in since the cache volume only exists at runtime, not at image build.
- OPA admission policy: added `HF_XET_FIXED_DOWNLOAD_CONCURRENCY` and `TOKIO_WORKER_THREADS` to allowed pod env vars
- Admission controller source repository moved from `rayonlabs/sek8s` to `chutesai/sek8s` (`admission_controller_repo` default).
- LUKS build dependencies (`cryptsetup`, `dhcpcd-base`, `openssl`, `xfsprogs`, `e2fsprogs`) are now installed via `system_packages` during base image setup instead of a late `chroot apt-get install` in `luks_encrypt.yml`, removing a network-dependent install step from the encryption stage. Packages still land in the final image via the rootfs backup/restore.
- Renamed the k3s boot helpers for clarity: `k3s-config-init.{sh,service}` → `k3s-pre-start.{sh,service}` and `k3s-cluster-init.sh` / `k3s-cluster-init.service.j2` → `k3s-post-start.{sh,service}` (Ansible tasks `setup_config_init.yml` / `setup_cluster_init.yml` → `setup_pre_start.yml` / `setup_post_start.yml`; RTMR3 measurement paths updated to match). Pre-start regenerates the k3s config before the daemon starts; post-start runs the `cluster-init/` scripts afterward.
- k3s now sets `kube-controller-manager-arg: terminated-pod-gc-threshold=50` (default is 12500, so terminal-phase pods effectively never get reaped on a single-node miner). This bounds the `Completed`/`Error` pods and graceful-shutdown tombstones that accumulate across reboots. Set in both `k3s-pre-start.sh` (the authoritative config regenerated each boot) and the role default.
- Pinned the guest HWE kernel to an exact version (`guest_hwe_kernel_version`, currently `6.17.0-35.35~24.04.1`) instead of riding the rolling `linux-image-generic-hwe-24.04` meta. The build installs the meta at the pinned version and drops an apt preferences pin (priority 1001), so the guest kernel — and therefore the RTMR/measurement baseline — is reproducible across rebuilds rather than silently advancing when Canonical ships a new HWE kernel. This is **not** a kernel change versus the previously-running image (it was already on `6.17.0-35`, the current latest HWE for noble; `6.18` is not yet in the archive). Constraints: the kernel must stay `>= 6.16` for the RTMR3 `tsm-mr` sysfs interface; bumping is now a deliberate one-line `guest_hwe_kernel_version` change and opts out of automatic HWE kernel security updates.
- Consolidated boot-time Helm chart management into one source of truth per chart. `04-helm-chart-upgrade.sh` now reconciles each `/etc/chutes/charts/<name>.conf` (version + values + flags) whenever the conf's content hash changes (or the release is `failed`), replacing the three separate mechanisms it had before — `chart-versions/` markers, `chart-configs/`, and `chart-upgrade-overrides/` scripts. Because the trigger is the spec hash, a version bump and a values change are handled identically: values changes now apply (the previous version-drift check skipped them), so the GPU operator's `--disable-openapi-validation` is an `EXTRA_FLAGS` field rather than a bespoke override script. Applied-state markers live on the persisted storage volume, so reconcile is once-per-spec-change with no helm-revision churn.
- Measured the chart specs into RTMR3 (`/etc/chutes/charts` added to the chutes-miner-vm measurement list) so the pinned chart versions, values, and flags cannot be tampered with on the root image.
- Every chart spec must pin an exact `VERSION` — the reconciler refuses to run helm without one (no "latest"/installed resolution), so the measured spec fully determines what runs and a third party can reproduce/audit it. Prometheus is now pinned via a new `prometheus_chart_version` var (build-time install and boot-time reconcile both use it; the monitoring role asserts it is set).
- Chart values live in readable YAML files at `/etc/chutes/charts/values/<chart>.yaml` (loaded via `helm -f`) instead of inline `--set` strings, so values are diffable across versions. The build-time install and the boot-time reconcile use the same values file (single source of truth), and the file is hashed alongside the `.conf` so a values change re-triggers a reconcile. The values dir is under `/etc/chutes/charts`, so it is measured into RTMR3 with the specs.
- The boot-time Helm chart reconcile (`04-helm-chart-upgrade.sh`) is fail-closed for **every** chart, Prometheus/monitoring included: any chart that cannot be reconciled to its measured spec — a failed upgrade, a missing/uninstalled release, an unreadable helm/API state, or a conf missing `RELEASE`/`NAMESPACE`/`CHART` — powers the VM off instead of being skipped, so an attested node either converges to the measured charts or goes down. Each chart first gets a few in-boot retries (`RECONCILE_ATTEMPTS`, default 3; `RECONCILE_RETRY_DELAY`, default 5s) to absorb transients against the local cluster; an unchanged spec is skipped without touching helm.
- Boot-time at-rest re-encryption (`00-reencrypt-secrets.sh`) now **verifies** every secret and configmap is actually encrypted at rest — by inspecting the kine rows directly — before purging history or writing its run-once "done" marker, rather than trusting that `kubectl replace` ran. The verifier returns a boolean status (not a raw failure count) and ignores kine tombstone rows (`deleted != 0`), so secrets/configmaps created and deleted at build time — which the online re-encrypt loop can't reach because the apiserver no longer lists them — aren't misread as live plaintext on a fresh volume; the purge step also scrubs any plaintext left in those tombstone values. The marker is self-validating (honored only when rows are verified sealed), so a stale marker from an earlier false-success run re-runs instead of permanently skipping.
- Hardened the system-manager privileged-remove grant in the guest image. The sudoers rule no longer allows bare `/usr/bin/rm` (root `rm` with any arguments); it now allows only `/usr/local/bin/cache-rm`, a new path-restricted wrapper that refuses to remove anything that isn't a direct child of the HF cache base (rejecting the base itself, deeper subtrees, and symlink/`..` escapes). The wrapper is installed by the system-manager role and measured into RTMR3 (`tdx-measure-miner.conf`) so the root binary the grant points at cannot be swapped on the root image. Only the chutes-miner-vm build installs system-manager, so the wrapper is not present on (or measured in) the tee-gpu-vm image.
- Admission-controller TLS is now fully ephemeral and generated per-VM at boot. `generate-admission-cert` mints a fresh CA + server cert on every boot and injects the matching `caBundle` into the webhook manifests. This makes RTMR3 reproducible across rebuilds — the build-time CA (random key, random serial, build-clock validity dates) was previously drifting the measurement on every build, along with the two webhook manifests that embed its `caBundle`. The CA/server cert that `setup-tls` still generates at build time is a throwaway used only for the build's admission-controller health check; it is stripped before the image is sealed.
- Webhook manifests (`validating-webhook.yaml`, `mutation-webhook.yaml`) now bake a deterministic `caBundle: __ADMISSION_CA_BUNDLE__` placeholder. The real base64(ca.crt) is substituted into the storage (bind-mounted) copy at boot by `generate-admission-cert`, **after** `rtmr3-verify` confirms the placeholder copy still matches the measurement — so the live caBundle is never measured and injection never trips the RTMR3 integrity check. `generate-admission-cert.service` is reordered `Before=k3s.service` to land injection in the post-verify / pre-apply window.
- `generate-admission-cert` now fails closed (powers the VM off) if a webhook manifest is missing at boot, rather than silently skipping injection and leaving the webhook pointing at the placeholder CA. Debug builds set `GENERATE_ADMISSION_CERT_DEBUG_MODE=true` (`/etc/default/generate-admission-cert`) to warn-and-continue for troubleshooting, mirroring `rtmr3-verify` / `gpu-verify`.
- `00-reencrypt-secrets.sh` paths (`STATE_DB`, `ENCRYPTION_CONFIG`, `K3S_CONFIG`,
  `LOG_FILE`) are now environment-overridable (production defaults unchanged) so the
  script can be exercised against an isolated k3s in integration tests. Corrected the
  stale header comment that claimed the build-time `state.db` is deleted on fresh boot.
- InfiniBand setup (`gpu` role) now installs `nvlsm` pinned to `2025.10.12-1` via the new `nvlsm_version` var. NVIDIA's CUDA repo can publish a `Packages` index entry for a newer `nvlsm` before uploading the matching `.deb`, so an unpinned install can resolve a candidate version that 404s and fail the guest image build; bump `nvlsm_version` to the newest version whose `.deb` resolves when updating.
- Guest monitoring now exposes the in-VM Prometheus server on `NodePort` 30090 (`server.service.type=NodePort`, `server.service.nodePort=30090`) instead of the chart-default `ClusterIP`, so the control-plane `chutes-monitoring` federating Prometheus can scrape each TEE VM at `<vm-ip>:30090/federate`. The guest UFW rule for 30090 and the host NodePort range (30000–32767) were already in place; only the service type was missing. Because it ships as a chart spec (`prometheus.conf`), the new hash-triggered reconcile also applies this values-only change on nodes that kept their persisted k3s storage across an image update — which the old version-drift mechanism could not.

### Fixed
- Fix LUKS key confirmation on first boot: freshly provisioned volumes now set the KEY_ADDED flag so confirm_rotation sends rotated=true, preventing the API from discarding the applied passphrase and bricking the volume on subsequent boots
- Normalize PCI BDF addresses in gpu-verify to strip domain prefix and lowercase before comparison, fixing mismatches between sysfs and nvidia-smi formats (e.g. `0000:a1:00.0` vs `00000000:A1:00.0`)
- System manager no longer crash-loops waiting for k3s: made `ReadOnlyPaths=/run/k3s/containerd` optional so the service starts immediately on boot even if k3s hasn't created the socket yet
- Attestation proxy startup probe: increased tolerance from 65s to 310s as a safety net for slow boots
- k3s boot ordering: added `After=attestation-service.service` so the attestation-proxy pod isn't scheduled before the host attestation socket and TLS certs exist
- attestation-proxy no longer fails its startup health probe after a reboot. The proxy's `/health` returns 503 until the attestation Unix socket (`/run/attestation-service/attestation.sock`) is bound, but that socket is created by the host `attestation-service` — a `Type=simple` unit, so systemd considers it "started" at process fork, ~2s before uvicorn actually binds the socket. k3s only orders `After=` that unit, so the proxy could start in the gap and churn on the failing probe (surfacing as `Unknown`/`Completed` pods after reboot). The proxy DaemonSet now has a `wait-for-attestation-socket` init container that blocks on the real socket file before the main container starts.
- Debug-build secrets encryption now actually works (it was silently off). Two defects compounded:
  - The baked debug key base64-decoded to **44 bytes**; secretbox requires exactly **32**, so the apiserver rejected it (`got 44, expected one of [32]`) whenever encryption was actually wired up. Replaced with a valid 32-byte key.
  - `k3s-pre-start.sh` checked for `/run/chutes/k3s-encryption-config.yaml` to decide whether to add `encryption-provider-config`, but on debug builds that file was only copied later by k3s.service's `ExecStartPre` (after pre-start runs), so the arg was never added and the apiserver ran without encryption. Pre-start now materializes the debug key from `/etc/chutes/` into `/run/chutes/` before its own check, matching the boot stage at which prod's initramfs provides it.
- Pods (notably attestation-proxy) no longer get wedged after an ungraceful shutdown/reboot. k3s runs `KillMode=process` and the shutdown backstop force-kills `containerd-shim` to free the storage bind mount, so pods were torn down without the kubelet removing their sandboxes; because containerd's metadata lives on the persistent cache volume, those half-killed sandbox records survived reboot and accumulated, leaving the kubelet holding multiple sandboxes for one pod (a split-brain it never converges). **Graceful node shutdown** is the fix: the kubelet now drains pods on shutdown via a `shutdownGracePeriod` KubeletConfiguration drop-in (written by `k3s-pre-start.sh` into the runtime `kubelet.conf.d`, since `/etc/rancher/k3s` is an initially-empty bind mount), paired with a `logind` `InhibitDelayMaxSec` drop-in so the shutdown inhibitor honours the drain window. Clean shutdowns now remove sandboxes properly instead of force-killing shims.
- Guest image build no longer fails at "Configure NVIDIA Container Toolkit for Docker" on reused build nodes. `nvidia-ctk runtime configure --runtime=docker` reads `/etc/docker/daemon.json` first and aborts with `unable to load config for runtime docker: EOF` when that file is 0 bytes / invalid JSON. This is residual state, not a bug in the pipeline: on a clean rootfs nothing creates an empty `daemon.json` (the `docker.io` package ships none and `nvidia-ctk` starts fine from an absent file), but a build interrupted mid-write on a long-lived/reused build VM can leave a truncated file behind. The gpu role now normalizes `/etc/docker/daemon.json` to valid JSON (`{}`) before invoking `nvidia-ctk`, making the step idempotent across rebuilds.

### Removed
- Removed the attestation-proxy `wait-for-credentials` init container. It re-checked the miner-credentials secret with an in-pod `kubectl get secret`, which requires pod networking (flannel/kube-proxy) to be up — so when the API ClusterIP route wasn't ready yet (early on a fresh boot, or after a sandbox recreate) the call hung and the pod stuck in `Init:0/2`. The secret is already required by the main container via `secretKeyRef` (`MINER_SS58`, `optional: false`), which the kubelet injects over its own host-network API client with no dependency on pod networking — so the gate is preserved and the proxy now reaches Ready independent of pod-network readiness. (Supersedes the earlier `--request-timeout` mitigation, which only turned the hang into an endless retry without removing the pod-network dependency.)
- Removed the boot-time CNI/runtime wipe (`cleanup_stale_runtime_state`) from `k3s-pre-start`. It wiped CNI IPAM (`/var/lib/cni/networks`) out from under containerd's sandbox metadata, which persists on the storage volume across reboots — leaving the old sandboxes un-teardownable (CNI DEL has no IPAM record). The result was an orphaned `NotReady` sandbox pile that grew every boot and a double sandbox-create per pod on each start. Kubelet graceful node shutdown (already configured) is the correct fix: pods drain cleanly so nothing is orphaned, and kubelet reconciles/GCs leftover sandboxes on boot.
- Deleted the unused `chutes-gpu/templates/monitoring-values.yaml.j2` Helm values template. It was never referenced by any task and described a chart structure the guest does not deploy.
- Removed the build-time git-clone settings (`admission_controller_repo`, `admission_controller_version`, `update_repository`, `update_dependencies`) from the admission-controller role defaults.
- `/etc/admission-controller/certs/ca.crt` and `ca.key` are no longer measured in RTMR3 (`tdx-measure-miner.conf`). They are ephemeral per-VM material that cannot — and should not — be reproduced by a third-party auditor. The admission-controller code and webhook rule set remain measured; only the ephemeral CA trust anchor for the loopback webhook is excluded. Build-time throwaway certs are stripped from the image at cleanup so no private key material ships in the sealed image.

## [1.3.0] - 2026-05-18

### Added
- **Ephemeral k3s admin credentials**: The k3s cluster admin kubeconfig is now
  purged at two points in every boot cycle — once during initramfs before any
  userspace runs, and once after cluster initialization completes — so it exists
  only while the cluster is actively serving requests.  Each purge is followed
  by an RTMR3 measurement: if the file is absent (expected), RTMR3 is unchanged;
  if it unexpectedly persists, its hash is extended into RTMR3 and attestation
  will reject the boot.  k3s regenerates the kubeconfig at startup so cluster
  operation is unaffected.
- **LUKS passphrase rotation**: Storage and cache volume passphrases are now
  rotated on every boot.  Rotation uses a two-phase key-slot approach
  (`luksAddKey` then `luksRemoveKey` after API confirmation) so the volume always
  has at least one valid key regardless of crash timing.  A fallback key is
  returned when a previous rotation was interrupted, ensuring clean recovery
  without operator intervention.  Legacy API responses continue to work
  unchanged.
- **k3s cluster secrets encryption**: Kubernetes Secret and ConfigMap values are
  now encrypted at rest.  The encryption key is fetched from the API at boot,
  wrapped with the same boot-token protection as LUKS passphrases, and written
  exclusively to tmpfs (`/run`).  The key is never written to persistent storage.
  A new key is generated when a storage volume is initialised for the first time;
  on all subsequent boots the same key is returned so existing data remains
  readable across reboots and image upgrades.  If the API does not yet supply a
  key, an identity-only configuration is written so k3s starts cleanly without
  encryption (no regression from current behaviour).
- **Expanded RTMR3 coverage**: The TDX RTMR3 measurement chain now covers
  additional deterministic components of the runtime stack.  The initramfs
  pass (pre-pivot_root) measures the sek8s application source, OPA admission
  policies, and k3s cluster-init scripts in addition to the existing system
  files; all newly added paths are also canonical-verified against build-time
  hashes so any offline modification powers off the VM rather than allowing
  a compromised image to boot.  A new `rtmr3-runtime-measure` systemd service
  extends this chain after bind mounts are established and before k3s starts,
  measuring the k3s static manifests from their storage-volume location; this
  confirms that the content k3s actually reads matches what was synced from the
  verified image.
- **`fetch_key` initramfs hook**: Added `sha384sum` to the set of binaries
  included in the initramfs image.
- `roles/rtmr3-measure`: new standalone role that extends TDX RTMR3 at boot
  with SHA-384 hashes of a configurable list of paths (defaults: SSH keys,
  passwd, shadow, sudoers).  An `initramfs-tools` hook bakes the measurement
  script and path config into the initramfs (covered by RTMR1) so neither can
  be tampered with without changing RTMR1.  Any offline modification to a
  measured path — e.g. SSH key injection into an unencrypted image — produces
  a different RTMR3 that verifiers can detect at session start.
- `tdx-rtmr-extend`: small C binary installed to `/usr/local/bin/` that
  extends a TDX RTMR via `/dev/tdx_guest` ioctl (V2 and V3 ABIs) with a
  sysfs fallback for kernels ≥ 6.16.  Does not require libtdx-attest at
  runtime.
- `verify-access-config`: Python script installed to `/usr/local/bin/`
  for use by the partner inside the VM.  Displays SSH keys (fingerprints +
  comments), sshd config, user accounts, password status, and sudo rules.
  Replays the SHA-384 extend chain to compute the expected RTMR3, reads the
  live value from a TDX quote, and reports PASS/FAIL.  The script itself is
  in the measurement list so any tampering changes RTMR3.
- `chutes-miner-vm.yml` and `tee-gpu-vm.yml`: added `rtmr3-measure` play after
  security hardening and SSH key injection so the final on-disk state (including
  partner SSH keys) is what gets measured at boot.
- `guest-tools/scripts/compute-rtmr3.sh`: compute the expected RTMR3 at build
  time by mounting the final qcow2 read-only with `guestmount` and simulating
  the exact SHA-384 extension chain from `rtmr3-measure`. Eliminates the need
  to boot twice just to capture RTMR3 — the Ansible build runs this automatically
  and writes `<image>.rtmr3` alongside the qcow2 before the LUKS step.
- `ansible/guest/playbooks/chutes-miner-vm.yml`, `tee-gpu-vm.yml`: add
  `compute-rtmr3` play that runs `compute-rtmr3.sh` automatically after
  `finalize-vm-image` and before `luks`/`prime-vm`, writing the expected RTMR3
  to `<final_img_path>.rtmr3`.
- `playbooks/tee-gpu-vm.yml`: new dedicated TEE GPU VM build playbook, fully
  independent of `chutes-miner-vm.yml`. Includes `run-vm`, `common`, `gpu`,
  `benchmark`, `harden-ssh`, `lock-accounts`, `disable-console`, `security`,
  `rtmr3-measure`, `setup-ssh-access`, `cleanup-build-vm`, `finalize-vm-image`,
  and `prime-vm`. No k3s, admission controller, system-manager, cache-volume, or
  LUKS plays.
- `benchmark` Ansible role: self-contained TEE GPU VM image setup. Owns the full
  config volume stack (simplified `process-config.py`, `config-manager.service`,
  `var-config.mount`, `config-volume-validator.service`, `netplan-apply.service`)
  in addition to TDX/GPU attestation tools, LUKS helper, and storage setup service.
- `attest` in-VM tool: `attest dump` prints TDX hardware measurements (MRTD, RTMRs,
  MRSEAM); `attest verify` adds NVIDIA NRAS GPU attestation (ES384-signed JWT) and
  optional Intel Tiber Trust Services TDX remote verification.
- `luks-setup` in-VM tool: `luks-setup setup` performs full end-to-end LUKS2
  encryption of the benchmark storage volume (wipe, encrypt, format XFS, mount at
  `/data`); `luks-setup open` unlocks it after a reboot. Both commands default to
  `/dev/chutes-storage` and `/data`, requiring no arguments in the common case.
  The volume is intentionally not persisted to crypttab/fstab — explicit unlock
  is required on every reboot.
- Benchmark VMs use a simplified `process-config.py` (no k3s, miner credential, or
  Docker Hub logic) so the config volume can be created without miner credentials.
- `benchmark-storage-setup.sh` + `setup-storage-bind-mounts.service` (benchmark
  role): at boot, identifies the storage block device, creates a stable
  `/dev/chutes-storage` symlink and `/data` mount point. Auto-mounts the device
  if it already has a filesystem; logs `luks-setup` instructions otherwise.
  Service name matches the production service so existing systemd ordering
  constraints are satisfied without changes to `config-manager.service`.
- `docs/tee-gpu-vm.md`: operator reference for building and launching the TEE GPU VM.
- `docs/tee-gpu-vm-guide.md`: user-facing walkthrough covering SSH access, GPU
  verification, attestation, storage encryption, and network transparency.

### Changed
- **k3s server config**: Added `encryption-provider-config` pointing to the
  ephemeral key path described above.
- **k3s cluster-init**: `k3s-cluster-init.service` keeps `Requires=k3s.service`
  as the correct dependency. The secrets re-encryption script no longer stops and
  restarts k3s to perform the kine purge — DELETE and UPDATE operations now run
  online (SQLite WAL mode allows concurrent access), removing a systemd dependency
  cascade that was previously killing the service mid-run.
- **k3s secrets re-encryption marker**: The completion marker is now written only
  after both the kubectl re-encryption pass and the kine history purge succeed. A
  failed purge previously left plaintext dead rows and `old_value` data permanently;
  it now causes a full retry on the next boot.
- Moved libvirt/VM lifecycle handlers from `roles/run-vm/handlers/main.yml` to the
  top-level `ansible/guest/handlers/main.yml` so they are available to all guest
  roles rather than scoped only to `run-vm`.
- `gpu/tasks/device-setup.yml`: Docker NVIDIA Container Runtime is now configured
  here (alongside containerd) so benchmark images have Docker GPU support without k3s.
- `final_img_path` no longer appends a `-benchmark` suffix; use `build_env: "benchmark"`
  in inventory to produce a dedicated `image/benchmark/<version>.qcow2` output path.
- `chutes-miner-vm.yml` is now production-only — all `benchmark_build` conditions and
  the benchmark tools play have been removed. Benchmark builds use `tee-gpu-vm.yml`.
- **Playbook rename:** `site.yml` → `chutes-miner-vm.yml`. `tee-gpu-vm.yml` is a new
  dedicated TEE GPU VM build playbook (see Added).
- **Role refactor — single responsibility:** `harden-access` and `cleanup` were split
  into focused single-purpose roles. New roles: `harden-ssh` (sshd key-only auth),
  `lock-accounts` (password locking), `disable-console` (getty/serial masking + grub
  cmdline), `remove-ssh` (SSH and sudo removal for production builds), `setup-ssh-access`
  (partner key injection for TEE GPU VM), `cleanup-build-vm` (common build cleanup:
  cloud-init, infiniband, fstrim), `cleanup-orchestration` (k3s/attestation/admission
  teardown for production builds), `finalize-vm-image` (shutdown, undefine, move image).
- **`rtmr3-measure` role enhancements:**
  - Added `/etc/default/grub` to `rtmr3_measure_paths` and `rtmr3_canonical_paths` —
    any change to the GRUB kernel cmdline (e.g. re-enabling console) now changes RTMR3
    and fails the boot-time hash check.
  - `verify-access-config`, `tdx-rtmr-extend`, and `/etc/tdx-rtmr3-expected-hashes`
    are now set `chattr +i` (immutable) after install — accidental modification by root
    is blocked at the filesystem level.
  - `verify-access-config` gains a **Console Access Configuration** section: displays
    GRUB cmdline masking, checks live systemd state for all getty/serial services, and
    returns exit 1 if any console service is `active`.
- **`disable-console` role now sets GRUB default:** `GRUB_DEFAULT=0` and
  `GRUB_SAVEDEFAULT=false` are written to `/etc/default/grub`; `grub-set-default 0`
  pre-populates `/boot/grub/grubenv`. Together these ensure GRUB always selects the
  latest kernel entry deterministically without requiring a prime boot at the GRUB level
  (TDVF EFI variable priming still requires one actual boot cycle via `prime-vm`).
- **`prime-vm` role simplified:** removed ephemeral config/cache/storage volumes and
  dummy credentials. Now launches with `--image` + `--network-type user` only, polls
  the serial console log for `Linux version` (kernel first line), then force-kills.
  Works identically for both `chutes-miner-vm.yml` and `tee-gpu-vm.yml`.

### Fixed
- **LUKS attestation mTLS cert binding**: The ephemeral mTLS client certificate
  generated during `fetch_key_and_unlock` (init-premount) is now preserved across
  init stages so init-bottom (`setup_storage`) uses the same certificate for the
  `/luks/attest` call. The TDX quote REPORTDATA for `/luks/attest` now includes
  `nonce + cert_hash`, binding the quote cryptographically to the certificate
  presented in the mTLS handshake and matching the boot attestation pattern the
  API expects. Previously only the nonce was included, causing a 403 from the API.
- `setup_storage`: add `--batch-mode` and `timeout 60` to all `cryptsetup luksOpen`
  and `luksFormat` calls to prevent indefinite hangs in init-bottom; fix
  `purge_admin_kubeconfig` mount point from `/tmp` (not guaranteed in initramfs) to
  `/run`, and surface the mount error message instead of suppressing it.
- `process-config.py`: `apply_docker_hub_and_registries` now returns early with
  success when the `admission` group is absent and no Docker Hub credentials are
  present, instead of hard-failing. This prevented `config-manager.service` from
  starting in benchmark VMs (which have no admission controller).
- `attest verify`: GPU attestation now passes `options={"ppcie_mode": False}` to
  `get_evidence()`, matching how `chutes_nvevidence.NvClient.gather_evidence()`
  works — fixes evidence collection on H200s in Protected PCIe mode.
- `attest verify`: TDX verification replaced `trustauthority-cli` with
  `dcap_qvl.get_collateral_and_verify()` — no API key or config file required,
  same library used in production validator. `dcap-qvl` is now installed in the
  nvevidence venv.
- `verify-access-config`: `masked-runtime` (services masked via kernel cmdline
  `systemd.mask=`) is now accepted as a valid masked state alongside `masked`.
- Removed stale `trustauthority-cli` install task from `benchmark` role — nothing
  in the codebase calls it; remote attestation is handled by `attest.py` + `dcap_qvl`.
- Console access regression: `disable-console` play was missing from `tee-gpu-vm.yml`
  after role refactor, allowing getty to run. Now included unconditionally for both
  build types.

### Removed
- `roles/harden-access` — split into `harden-ssh`, `lock-accounts`, `remove-ssh`,
  `disable-console`.
- `roles/cleanup` — split into `cleanup-build-vm` (common build cleanup) and
  `cleanup-orchestration` (k3s/attestation/admission teardown for production builds).

## [1.2.0] - 2026-05-05

### Added
- Boot-time Helm upgrade script (`04-helm-chart-upgrade.sh`) refactored into a generic multi-chart dispatcher; per-chart configs in `/etc/chutes/chart-configs/` and optional override scripts in `/etc/chutes/chart-upgrade-overrides/` support custom upgrade logic (e.g. GPU Operator CRD migration)
- GPU Operator boot-time upgrade override script handles CRD migration with `--disable-openapi-validation` and `operator.upgradeCRD=true` for persistent clusters upgrading across major chart versions

### Changed
- Updated sek8s to 0.3.0: HuggingFace cache improvements including download cancellation, stale revision purging, and isolated download subprocess.
- k3s upgraded from `v1.33.7+k3s1` to `v1.35.4+k3s1`
- CUDA toolkit upgraded from `13-0` to `13-2`
- NVIDIA driver package upgraded from `595.58.03-1ubuntu1` to `595.71.05-1ubuntu1`
- GPU Operator Helm chart upgraded from `v24.9.2` to `v26.3.1`; build-time install now uses `operator.upgradeCRD=true`
- Helm CLI upgraded from `v3.11.3` to `v3.20.2`
- OPA upgraded from `0.68.0` to `1.15.2` (0.x to 1.x major bump; existing policy tests confirmed passing)
- cosign pinned to `v2.6.3` (previously fetched `latest` at build time, non-deterministic; fixes CVE-2026-39395)
- `nv-attestation-sdk` constraint bumped from `^2.6.2` to `^2.7.0` in `nvevidence/`

### Fixed
- OPA validating policy (`chutes.rego`) no longer enforces pod-spec rules on Pod UPDATE operations, preventing the Job controller from being permanently blocked when removing tracking finalizers from completed CronJob pods that predate the `automountServiceAccountToken` policy.

## [1.1.0] - 2026-05-04

### Added
- nvidia-imex package (GPU memory mapping over NVLink).
- libnvidia-nscq package (NVSwitch Configuration and Query library).
- DKMS build verification step in device-setup.
- 

### Changed
- NVIDIA 595 drivers — guest stack moves from 590 to 595 driver branch.
  All packages now use unversioned names from the CUDA repo exclusively
  (no Ubuntu restricted packages). DKMS compiles kernel modules at install
  time (no prebuilt linux-modules-nvidia-*-open). Requires nvidia-dkms-open.
- Single version pin: `nvidia_pkg_version` replaces `nvidia_pkg_release_ubuntu`
  and `nvidia_pkg_release_cuda` in group_vars.
- k3s bumped from `v1.33.7+k3s1` to `v1.35.4+k3s1`.
- CUDA version bumped from `13-0` to `13-2`.
- NVIDIA driver package version bumped from `595.58.03-1ubuntu1` to `595.71.05-1ubuntu1`.
- GPU operator helm chart bumped from `v24.9.2` to `v26.3.1`.
- `extract-acpi.sh`: firmware path now overridable via `$TDVF_FIRMWARE` env var (defaults to `firmware/TDVF.fd`). Allows testing `OVMF.inteltdx.ms.fd` without modifying the script.

### Fixed
-

### Removed
- nvidia-utils, nvidia-compute-utils, xserver-xorg-video-nvidia (folded into
  nvidia-driver-open / nvidia-open in 595).
- Prebuilt linux-modules-nvidia resolution and assertion (replaced by DKMS).
- nvidia_pkg_release_ubuntu, nvidia_pkg_release_cuda, nvidia_firmware_pkg
  variables (replaced by nvidia_pkg_version).
-

## [0.2.7] - 2026-03-31

### Added
- RTX Pro 6000 host-side support: profiles for supported Ubuntu releases, BAR-size
  checks, CC-mode verification via GPU tools, topology guidance.
- Guest profiles with vCPU support; fewer CPUs reserved on the host so more capacity
  goes to workloads.
- `setup-tdx-host --install-tools-only` for updating host dependencies and symlinks
  without a full host setup; enables `chutes-reset-gpus`.
- Monorepo package refactor: `src/` layout with `sek8s`, `sek8s-common`, and
  `attestation-proxy` as separate packages. VM image version moved to
  `ansible/guest/VERSION`. Python target aligned to 3.12.

### Changed
- NVIDIA 590 drivers — guest stack moves to the 590 driver / Fabric Manager line.
  Requires VBIOS 96.00.CF.00.xx or newer.
- Docker Hub rate-limit handling and TTL alignment fixes.
- Static manifests and both webhooks refresh more reliably; k3s vs Fabric Manager
  startup ordering tightened; storage mounts carry sync markers to reduce
  corruption risk on bad boots. Webhooks tuned for lower latency.

## [0.2.6] - 2026-03-25

### Fixed
- Updated nvidia-persistenced timeout configuration to prevent service startup
  failures.

## [0.2.5] - 2026-03-24

### Added
- Docker credentials support in the VM. Configure via config file or CLI; the VM
  handles sanitizing and setting up credentials for the admission controller and k3s.
- Pinned helm charts to the VM with automatic upgrade and signature verification on
  boot (no volume refresh required).

### Changed
- Memory arguments updated with numactl args and host-side NUMA config for
  performance optimization. Removed prealloc for shared memory pages (wasted host
  resources).
- VM resources always sync from the root volume so updates apply properly across
  versions.
- Certs and resources in k3s sync from static manifests (resolves SSL errors that
  previously required clearing the storage volume).
- Upgraded to latest 580 NVIDIA driver and Fabric Manager (stability fixes for TEE).

## [0.2.4] - 2026-03-18

### Fixed
- Updated VM launch RAM allocation to be based on GPU type. Previous flat allocation
  was a significant contributor to CUDA and memory issues.

## [0.2.3] - 2026-03-11

### Added
- Base image + overlay architecture with checksum verification in quick-launch.
  Prevents corruption-caused bad measurements and ensures VM + quick-launch version
  pairing matches expected measurements.
- Image management API: pre-populate images hosted by the validator; list, prune, and
  delete images via `chutes-miner tee image-[pull/list/delete/prune]`.
- Download option using aria2c for faster VM image downloads.
- Images moved out of the repo into `var/lib/chutes/`.

### Changed
- Network params tuned: reduced parallelism to address conntrack-related post-activation
  failures (~1-2% failure rate).
- Raw volumes now use XFS to allow for >16TB cache volumes. Existing ext4 volumes are
  backward compatible.

### Fixed
- Fixed a bug that prevented restarting the attestation-proxy in the attestation-system
  namespace (required VM restart in 0.2.1/0.2.2; resolved in 0.2.3 with normal kubectl).

## [0.2.2] - 2026-03-06

### Added
- Raw volume support. Existing qcow2 volumes continue to work; new volumes should use
  raw format.
- Updated cache cleaner image to check for GPU processes and VRAM threshold before
  cleaning.

### Changed
- System manager API updated to improve cache performance and avoid resource constraints
  during concurrent downloads.
- QEMU args updated to improve disk throughput (~50% improvement with raw volumes) and
  network performance.
- HF model download speed improved ~6-10x via system manager API updates.

### Fixed
- Fixed 500 errors from resource constraints during concurrent downloads in the system
  manager API.
