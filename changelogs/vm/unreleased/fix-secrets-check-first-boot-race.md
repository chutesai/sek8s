### Fixed

- Boot no longer intermittently powers off at the secrets encryption check. The check now runs after the cluster-init scripts that write Secrets, so a fresh datastore always has Secret rows to verify.
