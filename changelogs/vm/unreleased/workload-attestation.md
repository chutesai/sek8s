### Changed
- The mutating admission webhook's `timeoutSeconds` is `admission_webhook_timeout_seconds`
  (30) instead of 5, since it now runs cosign to pin pod images to their verified digest.
- Admission policy refuses image volumes (`volumes[].image`) on pods and pod templates in every
  namespace, so every image reference a pod carries is one the admission controller verifies
  and pins.
