### Added
- `ansible/guest/runtime-images.txt` lists the upstream images the guest pulls at runtime, each
  by tag and digest. `guest-tools/scripts/sign-runtime-images.sh` checks each tag still
  resolves to the listed digest, then signs each digest into a separate signature repository;
  the images are not copied.
- Cosign registry config accepts `signature_repository`. When set, the admission controller
  looks up that registry's signatures there (cosign's `COSIGN_REPOSITORY`); the image is still
  resolved and pulled from its own registry.

### Changed
- Clear initramfs-only boot state before switching to the real root: the provision nonce file
  is removed once the `/provision` call returns, and by the storage and VM TLS exit handlers.
- Images from `docker.io`, `gcr.io`, `nvcr.io`, `quay.io` and `registry.k8s.io` require a
  signature by the Chutes cosign key, looked up in `cosign_signature_repository`
  (`registry.chutes.ai/signatures`). With every registry now requiring a signature, a
  pod from any of them is pinned at creation to the digest that was verified. The `parachutes`
  entry is unchanged. The keyless `gcr.io/distroless` entry is removed; those images follow the
  `gcr.io` rule.
- cosign 2.6.3 → 3.1.6.
- The sandbox (pause) image is set by digest, taken from `runtime-images.txt`, with
  `--pause-image` and in the containerd config template. The build exports it to
  `/etc/chutes/containerd/images/mirrored-pause.tar` (measured), so it is not pulled at
  runtime.
- New `k3s-sync-containerd-assets.sh`, run before `k3s-pre-start.sh` on every boot, places the
  containerd config template and the image archives from `/etc/chutes/containerd/` into the k3s
  data directory on the storage volume, where k3s imports the archives at start. It compares
  by checksum, replaces copies that differ and removes archives the image does not ship, so a
  volume first used with an earlier VM image picks them up on its first boot with this image.
- New cluster-init step `97-prune-sandbox-images.sh` removes sandbox images other than the
  configured one from the runtime's image store.
- The mutating admission webhook's `timeoutSeconds` is `admission_webhook_timeout_seconds`
  (30) instead of 5, since it now runs cosign to pin pod images to their verified digest.
- Admission policy refuses image volumes (`volumes[].image`) on pods and pod templates in every
  namespace, so every image reference a pod carries is one the admission controller verifies
  and pins.
- The image build pulls the Chutes, GPU Operator and Prometheus chart archives once into
  `/etc/chutes/charts/archives/` (measured) and installs from them; the boot-time chart
  reconcile installs from the same archives. The Chutes chart is pulled with a signature check
  and keeps its `.prov` file, which the reconcile checks again. The GPU Operator and Prometheus
  archives are checked against `gpu_operator_chart_sha256` / `prometheus_chart_sha256`.
- `04-helm-chart-upgrade.sh` requires `CHART` to be an absolute chart archive path, includes the
  archive's digest in the change trigger, and makes no Helm repo call. `REPO_NAME` / `REPO_URL`
  are no longer read.
- The image no longer registers any Helm repo (`chutes`, `nvidia`, `prometheus-community`,
  `metrics-server`) or carries their cached indexes.

### Removed
- `k3s-images-helper pull` subcommand (no caller; the helper's profile grants it no network).
