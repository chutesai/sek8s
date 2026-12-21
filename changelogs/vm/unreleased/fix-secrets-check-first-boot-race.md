### Fixed

- Boot no longer intermittently powers off at the secrets encryption check. The check now runs after the cluster-init scripts that write Secrets, so a fresh datastore always has Secret rows to verify.

### Changed

- Updated the pinned checksum of Intel's SGX repository key file, which Intel republished on 2026-12-18 with a second signing key added.
