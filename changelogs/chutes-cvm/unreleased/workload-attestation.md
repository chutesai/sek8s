### Added
- `measurements generate` records `nvswitch_count` on every hardware entry: the NVSwitches the
  class passes through (0 for a host without any). The API requires the switch evidence of a
  1.6.0+ quote to cover exactly that many.

### Changed
- **Breaking:** every PCIe root port (GPU, NVSwitch, IB) is built with `hotplug=off`, at launch
  and in offline measurement generation. The guest's DSDT carries no hotplug methods for them, so
  RTMR0 attests that no device can be added to a running guest. This changes RTMR0 for every host
  class: this release attests only guest images 1.6.0 and later, whose measurements were
  generated with it. A host still running an older image installs the previous release with
  `install.sh --ref chutes-cvm-v0.3.0`.
- Host Fabric Manager pin 595.71.05 → 595.91.07, matching the guest NVIDIA driver.
- The launch config validates `network.vm_ip` and `network.bridge_ip`: both must be IPv4 (the
  bridge with a prefix), inside private address space (10.0.0.0/8, 172.16.0.0/12,
  192.168.0.0/16, 169.254.0.0/16, 100.64.0.0/10) and clear of the guest's pod and service CIDRs
  (10.42.0.0/16, 10.43.0.0/16); with `tap` networking the VM address must be in the bridge
  network and differ from the bridge address.
