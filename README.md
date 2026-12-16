# Primer

Primer installs Arch Linux, Debian, Fedora or NixOS on computers in a local
network over the network, without installation media. Primer runs on a Linux
computer (the *serving computer*). The computer to be installed (the
*target*) is booted from the network and installed without user interaction.
The result is a minimal system with SSH access for root and, optionally, for
a regular user. For the setup that follows, `primer inventory` prints an
Ansible inventory of the installed computers, and an [example
playbook](#example-immich-on-a-raid1-array) sets up the photo server Immich
on a RAID1 array.

Network boot (PXE) starts with a DHCP request in which the target's firmware
asks for an IP address and for a boot file. The existing DHCP server
continues to assign the IP address. Primer answers the same request as a
*ProxyDHCP* server: a DHCP server that assigns no addresses and supplies only
the boot information. The existing DHCP server therefore needs no
configuration change.

A target is installed only if it is listed in Primer's configuration and its
installation has been authorized with `primer arm`. Any other computer that
boots from the network is declined the installation and continues with its
next boot option, usually the local disk.

## Requirements

**Serving computer** (Linux):
- [uv](https://docs.astral.sh/uv/), `dnsmasq` and `sudo`;
- `ip` from iproute2, which most Linux distributions install by default;
- a connection to the targets' LAN. A wired connection is recommended:
  network boot relies on broadcast packets, and Wi-Fi loses more of them.

**Target**:
- x86-64 with UEFI firmware, with network boot (PXE over IPv4) enabled in the
  firmware setup;
- Secure Boot disabled, because the boot loader and the Arch Linux live system
  in which every installation runs are not signed for Secure Boot;
- at least 4 GiB of RAM, because the live system is loaded into RAM;
- one internal disk. **The installation erases all data on it.**

The target needs internet access through the LAN, because it downloads its
packages from the distribution's mirrors (for Debian also from the Arch
Linux mirrors, see [Distributions](#distributions)).

## Installation

1. Install uv and dnsmasq from the distribution's packages:

   ```sh
   sudo dnf install uv dnsmasq          # Fedora
   sudo apt install dnsmasq-base        # Debian/Ubuntu (no uv package, see below)
   sudo pacman -S uv dnsmasq            # Arch Linux
   ```

   Without a uv package, use the official installer:
   `curl -LsSf https://astral.sh/uv/install.sh | sh`. If `ip -V` fails,
   install the package `iproute2` (on Fedora: `iproute`).

2. Keep the dnsmasq system service disabled: `primer serve` starts its own
   dnsmasq process, and a running service would occupy the same ports.
   `sudo systemctl disable --now dnsmasq` disables and stops it.

3. Install Primer from PyPI, where it is published as `primer-pxe`:

   ```sh
   uv tool install primer-pxe
   ```

   This places the `primer` command in `~/.local/bin`. If that directory is
   not in `PATH`, run `uv tool update-shell`. `pipx install primer-pxe` works
   as well; `uv tool install .` installs from a clone of this repository.

Update with `uv tool upgrade primer-pxe`; uninstall with
`uv tool uninstall primer-pxe`.

Run `primer` as a regular user, not with `sudo`. `primer serve` starts only
dnsmasq through `sudo` and asks for the password once, because DHCP (UDP 67)
and TFTP (UDP 69) use ports below 1024, which require root; dnsmasq also
serves UDP 4011 (the PXE boot server, which tells the firmware the boot file
name) from the same process.

## Quick start

**1. Create the configuration.**

```sh
primer init
```

This creates `~/.config/primer/primer.toml` with values taken from the serving
computer: network interface, time zone, locale, keyboard layout and the SSH
public keys from `~/.ssh/*.pub`. Targets are installed with these settings.
Where several values were found, the first one is active and the others are
commented out below it. Review the file. Its profile installs Arch Linux;
[Distributions](#distributions) shows profiles for Debian, Fedora and NixOS.

**2. Download the boot files** (about 1 GB, stored in `~/.cache/primer`):
iPXE, the Arch Linux live system and the files of the distributions that the
profiles use. After adding a profile for another distribution, run it again.

```sh
primer fetch-assets
```

**3. Open the firewall ports** listed under [Firewall](#firewall).

**4. Start the server.** It runs until it is stopped with Ctrl-C.

```sh
primer serve
```

**5. Identify the target.** Boot the target from the network, usually through
the firmware's boot menu (entry "UEFI PXE IPv4" or similar). As it is not in
the configuration yet, its installation is declined and it continues with its
next boot option. `primer serve` logs its UUID (the SMBIOS system UUID stored
in the firmware) and the MAC address of the network interface it booted from:

```
boot from 192.0.2.57 (uuid='11111111-2222-4333-8444-555555555555' mac='02-00-00-00-00-01' serial=''): unknown machine ...
```

**6. Add the target** at the end of `~/.config/primer/primer.toml`:

```toml
[machines.web1]                                # web1: any name
uuid = "11111111-2222-4333-8444-555555555555"
mac = ["02:00:00:00:00:01"]
profile = "arch-server"
disk = "auto"                                  # the target's only internal disk
```

**7. Validate the configuration and authorize the installation.**

```sh
primer check       # reports configuration errors and missing boot files
primer arm web1    # authorizes one installation of web1, valid for 60 minutes
```

**8. Install.** Boot the target from the network again. It installs the
profile's distribution and reboots into the installed system; the duration
depends mainly on the download speed of the packages. `primer serve` and
`primer status` show the progress. Afterwards, log in as root with SSH:

```sh
ssh root@<IP address of web1>     # `primer inventory` shows the IP address
```

**9. Clean up.** Stop `primer serve` with Ctrl-C and close the firewall ports.

## Configuration

`~/.config/primer/primer.toml` contains three kinds of sections (the profile
settings of each distribution are listed under [Distributions](#distributions)):

```toml
[server]                       # the serving computer
interface = "eth0"             # network interface connected to the targets' LAN
# http_port = 8080             # default: 8080
# arm_ttl_minutes = 60         # default: 60; validity of an authorization by `primer arm`

[profiles.arch-server]         # installation settings, used by machines
distro = "arch"
# filesystem = "btrfs"         # default: "btrfs"; root file system: btrfs, ext4 or xfs
timezone = "Europe/Berlin"
locale = "de_DE.UTF-8"
keymap = "de-latin1"
packages = ["python", "sudo"]  # additional packages; Ansible requires python
ssh_authorized_keys = ["ssh-ed25519 AAAAC3Nz... admin@example.invalid"]
# mirror = "https://mirror.example.org/archlinux/$repo/os/$arch"
user = "admin"                # optional regular account
user_ssh_authorized_keys = ["ssh-ed25519 AAAAC3Nz... admin@example.invalid"]
user_sudo = true              # optional; sudo without a password

[machines.web1]                # one target
uuid = "11111111-2222-4333-8444-555555555555"
mac = ["02:00:00:00:00:01"]    # optional; recommended
hostname = "web1"              # optional; default: the machine name
profile = "arch-server"
disk = "auto"
```

Notes:
- **`disk`**: `"auto"` requires exactly one writable whole disk that Linux
  reports as non-removable. Some external drives report as non-removable,
  so disconnect them before using `auto`. To choose a specific disk, use
  its persistent name from `/dev/disk/by-id/`, for example
  `/dev/disk/by-id/nvme-EXAMPLE_DISK`.
  Kernel names such as `/dev/sda` are rejected because they can change between
  boots.
- **`ssh_authorized_keys`** requires at least one key: root has no password,
  so SSH with these keys is the only way to log in.
- **`user`** creates a regular account with a home directory. Like root, it
  has no password and logs in only with SSH, using the keys in
  `user_ssh_authorized_keys` (at least one is required). `user_sudo = true`
  allows it to run any command with `sudo` without a password and adds the
  `sudo` package. `primer init` writes a commented-out example with the login
  name of the user who runs it.
- **Do not put secrets in this file**: the installer is served over
  unencrypted HTTP.
- **Placeholder UUIDs:** some boards report a UUID that is shared by many
  boards. `primer check` reports such a UUID as a "firmware placeholder" and
  then requires `mac`, so that the target is identified by UUID and MAC
  address.
- **`address`**: if the interface has more than one IPv4 address, set
  `address` under `[server]` to the one to use.

Files:

| path | content |
|---|---|
| `~/.config/primer/primer.toml` | the configuration (`-c FILE` or `$PRIMER_CONFIG` selects another file) |
| `~/.cache/primer/` | boot files; safe to delete, `primer fetch-assets` downloads them again |
| `~/.local/state/primer/` | authorizations, installation records and an event log (JSON) |

`state_dir` and `assets_dir` under `[server]` change the location of the last
two directories. Deleting `~/.local/state/primer/arms/` revokes all
authorizations.

## Distributions

`distro` in a profile selects the distribution. Every installation runs in
the Arch Linux live system and installs the distribution with its own tools.
All of them get the same disk layout (GPT, a 1 GiB EFI system partition and a
root partition with the file system `filesystem`: `btrfs`, the default, `ext4`
or `xfs`), the systemd-boot boot loader, DHCP on the wired network interfaces
by systemd-networkd, DNS by systemd-resolved, and sshd. The btrfs file system
has no subvolumes; the root file system is its top level. The settings
`filesystem`, `timezone`, `locale`, `keymap` (a console keymap such as
`de-latin1`), `packages`, `ssh_authorized_keys`, `user`,
`user_ssh_authorized_keys` and `user_sudo` mean the same for every
distribution; `packages` takes the distribution's own package names.

| `distro` | installed with | other settings |
|---|---|---|
| `arch` | pacstrap | `mirror` |
| `debian` | debootstrap, then apt | `release`, `mirror` |
| `fedora` | dnf from Fedora's container image | `release` |
| `nixos` | nixos-install | `release` (required) |

### Arch Linux

The packages `base`, `linux`, `linux-firmware` and `openssh`, the tools of
the root file system, the profile's packages and the systemd-boot boot
loader, with the EFI system partition on `/boot`. `mirror`
replaces the live system's mirror list, for example with a local package
cache: `mirror = "http://pkgcache.example.invalid:9129/repo/archlinux/$repo/os/$arch"`.

### Debian

```toml
[profiles.debian-server]
distro = "debian"
# release = "stable"            # default: "stable"; or a code name such as "trixie"
# mirror = "http://deb.debian.org/debian"     # default: "http://deb.debian.org/debian"
packages = ["python3"]
ssh_authorized_keys = ["ssh-ed25519 AAAAC3Nz... admin@example.invalid"]
```

debootstrap installs Debian's standard base system; then apt adds the
kernel (`linux-image-amd64`), firmware (`firmware-linux`, `firmware-realtek`),
`systemd-boot`, `openssh-server`, `systemd-resolved`, `locales`,
`console-setup`, the tools of the root file system and the profile's
packages. The EFI system partition is
mounted on `/boot/efi`. The APT sources name the release by its code name, with
the components `main` and `non-free-firmware` and the security updates, so
a system installed from `stable` stays on that release. The console keyboard
layout is the X11 equivalent of `keymap`, from systemd's table.

debootstrap is not part of the Arch Linux live system: the installer puts it,
with Debian's archive keyring, into a separate directory with pacstrap. The
target therefore downloads from the Arch Linux mirrors as well.

### Fedora

```toml
[profiles.fedora-server]
distro = "fedora"
# release = 44                 # default: the release of the container image
packages = ["python3"]
ssh_authorized_keys = ["ssh-ed25519 AAAAC3Nz... admin@example.invalid"]
```

`primer fetch-assets` downloads the official Fedora container image of the
newest release and checks it against Fedora's CHECKSUM file. Its dnf installs
the package group `@core`, the kernel, `systemd-networkd`,
`systemd-boot-unsigned`, the glibc language pack of `locale`, `kbd-legacy`
(for keymaps such as `de-latin1`), the tools of the root file system and the
profile's packages, with Fedora's own repositories and keys. The EFI
system partition is mounted on `/boot`. systemd-networkd replaces
NetworkManager, and firewalld allows SSH. SELinux is enforcing; the
installer labels the files, because the live system runs without SELinux.
`release` installs another release than the container image's; packages may
name groups (`@development-tools`).

### NixOS

```toml
[profiles.nixos-server]
distro = "nixos"
release = "26.05"               # the channel nixos-26.05 and system.stateVersion
packages = ["python3"]          # attribute names in nixpkgs
ssh_authorized_keys = ["ssh-ed25519 AAAAC3Nz... admin@example.invalid"]
```

`primer fetch-assets` downloads Nix (the official binary tarball named by
`https://nixos.org/nix/install`, checked against the hash there). On the
target, Nix uses the new system's `/nix`, subscribes root to the channel
`nixos-RELEASE`, and `nixos-install` installs a
`/etc/nixos/configuration.nix` that Primer generates from the profile, next
to the `hardware-configuration.nix` of `nixos-generate-config`. The EFI system
partition is mounted on `/boot`. The network is configured with
`networking.useNetworkd`. To change the installed system, edit
`/etc/nixos/configuration.nix` and run `nixos-rebuild switch`.

## Commands

| command | function |
|---|---|
| `primer init` | create the configuration from the serving computer's settings; never overwrites an existing file |
| `primer check` | validate the configuration; list missing boot files and the ports the firewall blocks |
| `primer fetch-assets` | download iPXE, the Arch Linux live system and the files of the profiles' distributions (`--force`: again; `--arch-source URL`: another Arch Linux ISO directory) |
| `primer serve [-v]` | answer network-boot requests until stopped with Ctrl-C; `-v` logs every request |
| `primer arm NAME` | authorize one installation of NAME (`--ttl MINUTES`, `--reinstall`) |
| `primer disarm NAME` | revoke the authorization of NAME (`--all`: of every machine) |
| `primer status` | list machines, authorizations, completed installations and the last event |
| `primer inventory` | print an Ansible inventory of the installed machines (`--format yaml`, the default, or `ini`) |

`arm`, `disarm` and `status` also work while `primer serve` is not running.

## Firewall

`primer serve` needs these ports open on the serving computer:

| port | purpose |
|---|---|
| UDP 67 | ProxyDHCP: boot information in reply to the target's DHCP request |
| UDP 4011 | PXE boot server: after the ProxyDHCP answer, UEFI firmware asks here for the boot file name (see [How it works](#how-it-works)) |
| UDP 69 | TFTP, the file transfer protocol of PXE firmware: download of the iPXE boot loader |
| TCP 8080 (`http_port`) | HTTP: boot script, kernel, live system, installer |

Open the ports only for the duration of the installation. Do not restrict
UDP 67 to source addresses of the subnet: the target sends its first request
from `0.0.0.0`, because it has no IP address yet. To find the active
firewall, run `systemctl is-active firewalld ufw nftables`.

`primer check` and `primer serve` report for each port whether the firewall
lets it in on `interface`: `open`, `blocked` or `unknown`. They ask firewalld
(`firewall-cmd`), and read ufw's rules (`ufw status`) and the nftables rule
set (`nft list ruleset`), all as root through `sudo -n`, which never asks for
a password; firewalld asked without root would open a password dialog on the
desktop. `primer check` therefore reads the rules only if sudo needs no
password at that moment, and reports `unknown` otherwise; `primer serve`
reads them right after sudo has started dnsmasq. Rules whose effect depends
on more than the port and interface, such as source addresses or firewalld's
rich rules, make the answer `unknown`.

**firewalld** (Fedora, RHEL, openSUSE). Find the zone of the interface with
`sudo firewall-cmd --get-active-zones`, then:

```sh
zone=public
sudo firewall-cmd --zone=$zone --add-port=67/udp --add-port=69/udp --add-port=4011/udp --add-port=8080/tcp
# close (without --permanent, a reboot also removes these rules):
sudo firewall-cmd --zone=$zone --remove-port=67/udp --remove-port=69/udp --remove-port=4011/udp --remove-port=8080/tcp
```

**ufw** (Ubuntu, Linux Mint). ufw rules persist across reboots; delete them
afterwards.

```sh
sudo ufw allow in on eth0 to any port 67,69,4011 proto udp
sudo ufw allow in on eth0 to any port 8080 proto tcp
# close:
sudo ufw delete allow in on eth0 to any port 67,69,4011 proto udp
sudo ufw delete allow in on eth0 to any port 8080 proto tcp
```

**nftables** (`nftables.service`, for example on Arch Linux). Add the rules to
the existing input chain; `sudo nft list ruleset | grep -B3 'hook input'`
shows its table and chain name.

```sh
sudo nft insert rule inet filter input iifname eth0 udp dport '{ 67, 69, 4011 }' accept comment primer
sudo nft insert rule inet filter input iifname eth0 tcp dport 8080 accept comment primer
# close: list the rule handles, then delete each rule by its handle
sudo nft -a list chain inet filter input | grep primer
sudo nft delete rule inet filter input handle <handle>
```

## Troubleshooting

`primer serve` follows each network boot through its steps (see
[How it works](#how-it-works)). When a target stops after one of them, it logs
a warning that names the likely cause, for example:

```
192.0.2.57 did not request the boot script within 20 s of starting iPXE: TCP 8080 (HTTP) may be blocked by the firewall
```

Run `primer serve -v` to log every DHCP, TFTP and HTTP request. A successful
network boot logs the following lines in this order. The first missing line
identifies the failing step:

| log line | cause if the line is missing |
|---|---|
| `dhcp: … PXE(eth0) <MAC> proxy` | the request does not reach Primer: UDP 67 blocked, wrong `interface`, or the target does not network-boot in UEFI mode |
| `dhcp: … bootfile name: snponly.efi` | UDP 4011 blocked |
| `tftp: sent …/snponly.efi`, then `tftp: sent …/autoexec.ipxe` | UDP 69 blocked; Secure Boot enabled (if only the first line appears) |
| `"GET /boot.ipxe …"` | TCP 8080 blocked |
| `boot from … : <reason>` | installation declined; `<reason>` states why |

The line `tftp: error 8 User aborted the transfer`, sometimes followed by
`tftp: failed sending …/snponly.efi`, directly before `tftp: sent
…/snponly.efi` is expected: the firmware first requests only the file size.
If the log stops after `tftp: sent …/autoexec.ipxe`, iPXE cannot reach the
HTTP port: after 15 seconds the target's screen shows `primer: no answer from
http://…/boot.ipxe - is TCP 8080 open on the serving computer?`, and the
firmware continues with its next boot option.

Reasons for declining an installation:

| reason | remedy |
|---|---|
| `unknown machine uuid=… mac=…` | add a `[machines.NAME]` section for the target |
| `… is not armed` | run `primer arm NAME` |
| `authorization … expired` | run `primer arm NAME` again; `--ttl MINUTES` sets a longer validity |
| `configuration of … changed after it was armed` | review the change, then run `primer arm NAME` again |
| `an installation already started` | the target rebooted during an installation: inspect the target, then run `primer arm NAME` again |

Other problems:
- **Secure Boot violation reported by the target**: disable Secure Boot in
  its firmware setup.
- **"INSTALLATION FAILED" on the target's screen**: the reason is shown there
  and in the `primer serve` log. The authorization is revoked; fix the cause,
  then run `primer arm NAME` to authorize a new attempt.
- **The target boots from another network-boot server**, or `primer serve`
  logs nothing: another PXE server on the LAN (for example a NAS, a dnsmasq
  service or Windows Deployment Services) answers first. Stop it while
  Primer runs.

## Safety

Primer never modifies a target that is not authorized. A disk is erased only
if all of the following conditions are met:

1. The target's UUID (and MAC address, if `mac` is set) matches exactly one
   `[machines.NAME]` section.
2. `primer arm NAME` was run less than `arm_ttl_minutes` ago.
3. The machine's configuration and profile have not changed since then.
4. The target has no recorded completed installation, or it was armed with
   `--reinstall`.
5. In the live system, the installer reads the UUID and the MAC addresses from
   the Linux kernel. The server confirms that the UUID is the configured one
   and that the network interface the target booted from is present. One
   authorization allows one installation: if the target reboots during the
   installation, no second installation starts.
6. The disk exists, is a whole disk, and none of its partitions is mounted or
   used as swap. Before erasing, the target's screen shows a 10-second
   countdown; Ctrl-C on the target cancels the installation.

Primer protects against operator mistakes and against computers that
network-boot unintentionally. It does not protect against attackers on the
LAN: any device on the LAN can download the installer scripts and, while a
machine is armed, use up its authorization.

## How it works

1. The target's firmware broadcasts a DHCP request (to UDP port 67) that
   identifies it as a PXE client. The existing DHCP server offers an IP
   address. Primer's dnsmasq answers as a ProxyDHCP server: it offers no
   address, only the information that the serving computer is a PXE boot
   server.
2. Once the firmware has its IP address, it asks the boot server for the
   boot file: it sends a second DHCP request directly to the serving computer,
   to UDP port 4011, the port of the PXE boot server. dnsmasq answers with the
   file name `snponly.efi`.
3. The firmware downloads that file over TFTP (UDP port 69): iPXE, a network
   boot loader that, unlike the firmware, can download over HTTP and run
   scripts.
4. iPXE downloads the script `/boot.ipxe` from Primer's HTTP server and sends
   the target's UUID and MAC address.
5. Primer checks the conditions listed under [Safety](#safety). If they are
   not met, iPXE receives the `exit` command, and the firmware continues with
   its next boot option.
6. If they are met, iPXE downloads the Arch Linux live system over HTTP and
   boots it with a single-use installer URL. The installer verifies the UUID
   and MAC addresses again, partitions the disk, installs the profile's
   distribution with that distribution's own tools (see
   [Distributions](#distributions)), reports completion to Primer and
   reboots.

## Ansible

`primer inventory` prints the installed machines as an Ansible inventory,
grouped by profile (with `-` replaced by `_`), with the IP address each
machine had when its installation completed and `ansible_user=root`. The
format is YAML, or INI with `--format ini`:

```sh
primer inventory > inventory.yml
primer inventory --format ini > inventory.ini
ansible-playbook -i inventory.yml site.yml
```

To keep these IP addresses from changing, add a DHCP reservation for each
machine's MAC address. Confirm the recorded address and SSH host key before
running a playbook, especially after reinstalling. Use a current Ansible
release on the controller. Ansible needs Python on the machines:
`packages = ["python"]` in an Arch Linux profile, `["python3"]` in a Debian
or Fedora profile.

### Example: SSH keys and everyday tools

[`examples/base/`](examples/base/) is a playbook for any machine installed
with Arch Linux, Debian or Fedora. It installs vim, htop, tmux, less, rsync,
curl and bash-completion (`convenience_packages`), and adds the public keys
`authorized_keys` to `~/.ssh/authorized_keys` of the account
`authorized_keys_user` (`root` by default). `authorized_keys_exclusive:
true` removes all other keys from that file, including those Primer
installed, so that a key taken off the list can no longer log in; the list
must then contain the key Ansible logs in with. The settings, with comments,
are in [`group_vars/all.yml`](examples/base/group_vars/all.yml); the keys
must be set:

```yaml
authorized_keys:
  - ssh-ed25519 AAAAC3Nz... admin@example.invalid
  - "{{ lookup('ansible.builtin.file', '~/.ssh/id_ed25519.pub') }}"
```

```sh
cd base                                           # the copy of examples/base
ansible-galaxy collection install -r requirements.yml
primer inventory > inventory.yml
ansible-playbook -i inventory.yml base.yml --limit NAME
```

### Example: Immich on a RAID1 array

Copy [`examples/immich/`](examples/immich/) out of the checkout before
adding local disk IDs or inventory. It targets Arch Linux, Debian 13+
or Fedora 41+, with systemd, cgroup v2, and root SSH access. The target
needs access to its package mirrors, GHCR and Docker Hub. Check the
[Immich hardware requirements](https://docs.immich.app/install/requirements),
especially if leaving machine learning enabled.

1. Creates a RAID1 array (mdadm) `/dev/md/data` of two whole drives, puts
   one partition with `btrfs` (default), `ext4` or `xfs` on it, and mounts it
   on `/srv/data`. Directly attached ATA/SATA drives get a 10-minute
   standby timer; other drives are left alone.
   mdmonitor reports the array's events to the journal (`journalctl -t
   mdadm-alert`); a failed or missing drive also to the terminals of
   logged-in users;
2. Runs [Immich](https://immich.app) (photo and video management, with
   backup from the mobile apps) in rootless Podman containers, as systemd
   user services of the regular account `immich`. The array holds only the
   files that cannot be generated again: the photos and videos, profile
   pictures and Immich's nightly database backups, in `/srv/data/immich`.
   The database, thumbnails, transcoded videos and machine-learning models
   are in the home directory of `immich`, on the system disk, which is
   usually faster; if they are lost, Immich generates them again, and the
   database can be restored from a backup on the array;
3. Adds a dedicated nftables input policy that allows the active SSH port
   and Immich's HTTP port from any source. It leaves other tables and
   forwarding rules intact. If firewalld is running, the playbook also
   opens Immich's port in the active and default zones without reloading it.
   On a shared host, set `immich_manage_firewall: false` to manage access
   yourself, or add TCP ports via `firewall_tcp_ports`. To remove an applied
   policy, run `systemctl disable --now primer-immich-firewall.service`, then
   `nft delete table inet primer_immich` if the table still exists. Remove
   any port openings in firewalld separately. If an older example replaced
   your system firewall, restore it separately with console access.

**Spinning down.** Use `raid_spindown_minutes` to adjust the standby timer
or set it to `0` to leave it unmanaged. Immich keeps its database and
thumbnails off the array, which is mounted with `noatime`. The drives do
not spin down

- while the new array copies one drive to the other, which takes hours on
  large drives (`cat /proc/mdstat` shows the progress; the playbook reports
  it);
- when photos or videos are uploaded or opened in full, and during Immich's
  nightly tasks: the database backup at 2:00 and the integrity checks at
  3:00, whose checksum check reads the photos and videos for up to an hour
  every night. It can be turned off or rescheduled in Immich under
  Administration > Settings.

`hdparm -C /dev/disk/by-id/…` shows whether a drive is spinning (`active/idle`)
or not (`standby`).

The settings, with comments, are in
[`group_vars/all.yml`](examples/immich/group_vars/all.yml). The two drives
must be set, by their persistent names from `/dev/disk/by-id/` on the
machine; to set them for one machine, put them in `host_vars/NAME.yml` next
to `immich.yml`:

```yaml
raid_disks:
  - /dev/disk/by-id/ata-EXAMPLE_DRIVE_1
  - /dev/disk/by-id/ata-EXAMPLE_DRIVE_2
```

For a new array, select two separate whole drives you intend to dedicate
to Immich. The playbook refuses drives in use or with detectable storage
signatures unless explicitly wiping inactive drives with `raid_wipe: true`.
A drive without a detectable signature is not necessarily empty.
`raid_assume_clean: true` skips the initial synchronization; use it only
if the drives' contents are already identical. With Ansible installed on
the computer that runs Primer:

```sh
cd immich                                         # the copy of examples/immich
ansible-galaxy collection install -r requirements.yml
primer inventory > inventory.yml
ansible-playbook -i inventory.yml immich.yml --limit NAME
```

Open `http://TARGET:2283/` from your LAN and register the administrator
account promptly: the first person to register becomes the administrator.
Use the same address in the mobile apps. If you changed `immich_port`, use
that port instead. No SSH tunnel or reverse proxy is required.

By default Immich listens on all interfaces over plain HTTP. Use a trusted
LAN or private VPN and do not forward this port from the public internet.
If you prefer an SSH tunnel or a local HTTPS reverse proxy, set
`immich_loopback_only: true`. The managed firewall then omits the Immich
port; allow the proxy's port explicitly if needed.

To upgrade, set `immich_version` and the database and Redis images of that
release, then rerun the playbook. On NixOS, use `services.immich` in
`configuration.nix` instead.

**Installing the operating system again** while keeping the photos and
videos on the array:

1. In Immich, create a current database backup: Administration > Job
   Queues > Create job > Create Database Dump. It is written to the array,
   next to the nightly ones.
2. Install the machine again with Primer. Its `disk` must name the system
   disk by its persistent name: `"auto"` refuses a machine with three
   drives, and the array's drives must not be selected.
3. Verify the reinstalled target's SSH host key and run the playbook with
   `raid_reuse_existing: true`. It requires the existing RAID1 on the two
   selected drives, with one partition of the configured file system type,
   and mounts that partition without creating or formatting storage.
4. Immich starts with a new, empty database. On the first visit, choose
   "Restore from backup" and select the backup from step 1. Immich then
   needs to generate the thumbnails and transcoded videos again, which were
   on the old system disk: Administration > Job Queues, "Generate
   Thumbnails" and "Transcode Videos", each for the missing ones.

## Development

```sh
uv sync               # .venv with primer (editable), pytest, ruff, ty
uv run ruff format    # format
uv run ruff check     # lint
uv run ty check       # type check
uv run pytest         # tests
uv run primer check   # run the CLI from the checkout
tools/netboot_test.py # network boot of a virtual machine (Docker), about 1.5 min
```

`tools/netboot_test.py` tests the network boot without installing anything:
in a privileged Docker container, an x86-64 UEFI virtual machine boots from
the network against `primer serve` from the checkout, next to a separate DHCP
server, through ProxyDHCP, UDP 4011, TFTP, iPXE and HTTP to primer's boot
decision. Its scenarios check that an unknown machine is declined, that an
armed one is authorized and loads the live system's kernel, and that a
blocked UDP 4011, UDP 69 or TCP 8080 is reported. A scenario takes about 10
seconds, one with a blocked port about 30; `tools/netboot_test.py refuse
authorize` runs only the named ones, `--out DIR` keeps primer's log and the
machine's screen and console. The full installation of a distribution
(tens of minutes) is not part of it. GitHub CI runs only the checks that need
neither Docker nor a virtual machine; the Netboot workflow runs this test
when started by hand (Actions > Netboot > Run workflow, or
`gh workflow run netboot.yml`).

Primer is plain Python (≥ 3.11) without third-party runtime dependencies.
`src/primer/dnsmasq.py` documents the network-boot details,
`src/primer/provision.py` the safety rules. To add another distribution, add
a module in `src/primer/distros/` (interface: `src/primer/distros/__init__.py`)
and a bash file that defines `distro_install DISK` with the helpers in
`src/primer/installer/system.sh`; the network and authorization code needs no
change.

## Releases

The version is set in `src/primer/__init__.py`, and notable changes are
listed in [CHANGELOG.md](CHANGELOG.md). Pushing a tag `vX.Y.Z` that matches
the version runs the checks, publishes the package to PyPI as `primer-pxe`
and creates a GitHub release (`.github/workflows/release.yml`).

## License

Copyright the Primer contributors. Licensed under the [European Union Public Licence v. 1.2](LICENSE) (EUPL-1.2).
