### Added
- `ansible/guest/runtime-images.txt` lists the upstream images the guest pulls at runtime, each
  by tag and digest. `guest-tools/scripts/mirror-runtime-images.sh` copies each entry to a
  mirror registry by digest and signs it there.

### Changed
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
