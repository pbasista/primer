# Changelog

Notable changes, newest first. The version is set in
`src/primer/__init__.py`; tagging `vX.Y.Z` publishes it (see
`.github/workflows/release.yml`).

## 0.1.0

First release, published to PyPI as `primer-pxe` (the name `primer` is taken
there); the command is `primer`.

- **Network installation without installation media** of UEFI machines in an
  existing LAN: Primer answers network-boot requests as a ProxyDHCP server
  next to the existing DHCP server, which needs no change.
- **Explicit authorization.** A machine is installed only if it is in the
  configuration (by SMBIOS UUID and, optionally, MAC address) and was armed
  with `primer arm` for one installation; the identity is verified again from
  the running Linux kernel before the disk is touched.
- **Four distributions.** Profiles install Arch Linux (pacstrap), Debian
  (debootstrap and apt), Fedora (dnf from Fedora's container image) or NixOS
  (nixos-install), all from the Arch Linux live system, with the same disk
  layout (the root file system btrfs by default, or ext4 or xfs),
  systemd-boot, DHCP by systemd-networkd and SSH access for root and an
  optional regular user.
- **Firewall and stalled boots.** `primer check` and `primer serve` report
  which of the needed ports the firewall (firewalld, ufw or nftables) blocks.
  `primer serve` follows each network boot and warns when a target stops
  after a step, naming the likely cause; iPXE gives up on an unreachable
  boot script after 15 seconds with a hint on the target's screen, instead
  of trying for more than a minute.
- **`primer init`** writes a configuration from the serving computer's
  settings, with the settings left at their default commented out;
  `primer inventory` prints an Ansible inventory of the installed machines,
  in YAML (the default) or INI format.
- **An example Ansible playbook**, `examples/immich/`, for an installed
  machine: RAID1 on two whole drives (btrfs, ext4 or xfs), with recovery
  that reuses the existing file system without formatting it. By default,
  compatible ATA drives get a standby timer, and Immich runs in rootless
  Podman containers with direct LAN access. A dedicated firewall policy
  allows SSH and Immich without replacing the existing firewall.
- **An example Ansible playbook**, `examples/base/`, that installs everyday
  tools such as vim and adds SSH public keys to an account's
  `authorized_keys`, optionally as the only ones.
- **A quick network-boot test**, `tools/netboot_test.py`: a virtual machine
  boots from the network against the checkout in a Docker container, in
  about a minute and a half.
