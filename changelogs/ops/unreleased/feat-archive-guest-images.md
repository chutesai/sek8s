### Added

- `make archive-guest` (`guest-tools/scripts/archive-image.sh`) copies a published guest image set to `archive/<version>/` in R2, checking every artifact against the set's manifest before upload. `ARCHIVE_FROM`/`ARCHIVE_VERSION` move sets stored under older layouts; `DELETE_SOURCE=1` removes the source objects after the archive copy is verified.

### Changed

- `make publish-guest` also uploads the production image set to `archive/<version>/`, so each release stays downloadable after the next one is published.
