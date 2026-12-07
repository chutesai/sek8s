### Changed
- Host Fabric Manager pin 595.71.05 → 595.91.07, matching the guest NVIDIA driver.
- The launch config validates `network.vm_ip` and `network.bridge_ip`: both must be IPv4 (the
  bridge with a prefix), inside private address space (10.0.0.0/8, 172.16.0.0/12,
  192.168.0.0/16, 169.254.0.0/16, 100.64.0.0/10) and clear of the guest's pod and service CIDRs
  (10.42.0.0/16, 10.43.0.0/16); with `tap` networking the VM address must be in the bridge
  network and differ from the bridge address.
