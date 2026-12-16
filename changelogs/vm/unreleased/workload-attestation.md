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
    runs. A pod with no running `chute` container gets no quote.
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
  keeping capabilities the spec adds. The admission policy requires both on Pod creation.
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
  volume.
- On a debug build, a chart that fails to install (`02-helm-chart-install.sh`) ends that step
  with an error instead of powering the VM off, so
  `k3s-post-start` keeps the VM up for diagnosis (`K3S_POST_START_DEBUG`). Production builds
  power off as before.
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
- `/attest` from a non-pod caller returns evidence for just the listed GPUs when an ID is
  repeated, rather than for every GPU; a malformed container device record gets a pod no quote
  rather than an error.
- The attestation service reads `chutes-nvevidence` output while the command runs, so evidence
  larger than a pipe no longer hangs it, and kills a run that exceeds
  `NVEVIDENCE_TIMEOUT_SECONDS` (default 60).
- The admission controller treats a cosign run as rate-limited or the registry as unavailable
  only when cosign fails, from its error output, and only on phrases an image name cannot
  contain, so an image named like a rate limit no longer blocks verification of others.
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
- The admission policy and the mutating webhook accept only `ALL` (any case) as dropping every
  capability; the webhook replaces any other drop list with `["ALL"]`.
- The attestation service issues a workload quote only for a pod that carries
  `chutes/chute=true` and runs no container other than `chute`.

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
- `02-helm-chart-install.sh` waits until the admission webhook answers and both webhook
  configurations are registered (each webhook with a caBundle and a loopback URL, the validating
  one failing closed) before installing charts, and fails closed if either does not happen.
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
- `99-purge-kubeconfig.sh` describes what it removes (the boot admin kubeconfig, its copy and
  certificate) and what k3s keeps while it runs until `k3s-cluster-reset.sh` removes it.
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
- The boot chart install waits 35s between attempts (was 5s) and has a 600s limit (other boot
  steps keep 300s), so a short registry or signature-check outage does not power off the VM.
- The first boot step no longer re-encrypts and purges the k3s datastore, which is new every
  boot. It checks that every secret and configmap row is encrypted, including old revisions and
  deleted entries, and powers off the VM if one is not.
- `03-k3s-validator-auth.sh` only creates the `validator-auth` Secret; it no longer restarts the
  attestation proxy, whose pod waits for the Secret on the new cluster and starts with it.
  `02-k3s-label.sh` labels the node every boot without a run-once marker.

### Fixed
- A cosign run that times out is treated as a temporary failure, not an invalid signature, so
  the next admission retry verifies the image again. Before, the timeout was cached as a refusal
  for minutes, so one slow registry call could make the chart install fail every retry and
  power off the VM at boot.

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
