### Changed

- The guest image build checks the k3s sandbox (pause) image archive against a pinned SHA-256 (`k3s_pause_image_archive_sha256`). `ctr images export` can exit 0 having written an incomplete archive; the build now exports again until the archive matches the pin, and fails if it never does. The built image is unchanged.
