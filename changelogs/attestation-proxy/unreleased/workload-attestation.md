### Added
- `GET /kubeconfig` on the external port returns the validator cluster user's kubeconfig as
  `{"kubeconfig": "..."}`, read from the file named by `VALIDATOR_KUBECONFIG_PATH`. The request
  is signed by the VM's allowed validator key with the purpose `kubeconfig`; no other key and
  no other purpose is accepted, and the internal port does not serve the route. The response
  carries the same `X-Signature` body signature as proxied responses. When the file is absent
  or the setting is unset the route answers 503.
- The internal port, which chute pods call, sets `X-Chute-Pod-IP` on requests it forwards to
  the attestation service to the address the request arrived from, replacing any value the
  request carried. The external port does not forward that header.

### Changed
- The internal port takes the calling pod's address from the connection only; uvicorn no longer
  trusts `X-Forwarded-For` (sek8s-common servers run with `proxy_headers=False`).
- Upstream URLs are the fixed base followed by one normalised absolute path; a route path with
  an empty, `.` or `..` segment answers 404. Requests for `attest` and `devices` wait for an
  evidence slot whichever route reached them; `devices` reads the container runtime for a pod
  caller.

### Removed
- `/server/nvtrust/evidence` on both ports: the proxy answers 404 without forwarding the request,
  including on guests whose attestation service still serves the route. It was used only by
  chutes libraries before 0.6.0; `/server/attest` returns the GPU evidence with the quote.

### Fixed
- Every value of a repeated query parameter (such as `gpu_ids`) is forwarded; only the last
  was.
