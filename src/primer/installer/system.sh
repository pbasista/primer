# Helpers for distro_install(), which runs in the Arch Linux live system.
#
# Every distribution gets the same disk layout: a GPT partition table, a
# 1 GiB EFI system partition and a root partition with the file system
# OS_FILESYSTEM. The installed system is assembled below /mnt.

# Commands run in the installed system with arch-chroot inherit this PATH.
# The live system's lacks the sbin directories that Debian still has.
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

# live_ready: wait until the live system has finished booting (network,
# clock, pacman keyring and mirror list).
live_ready() {
    report "waiting for the live system to finish booting"
    systemctl is-system-running --wait >/dev/null 2>&1 || true
}

# partition_disk DISK ESP_DIR: partition and format DISK, mount the root
# file system on /mnt and the EFI system partition on /mnt$ESP_DIR.
# Sets ROOT_PART and ROOT_UUID.
partition_disk() {
    local disk=$1 esp_dir=$2 part
    report "partitioning $disk"
    sfdisk --wipe always --wipe-partitions always "$disk" <<'EOF'
label: gpt
size=1GiB, type=uefi
type=linux
EOF
    udevadm settle
    if [[ $disk =~ [0-9]$ ]]; then part=${disk}p; else part=$disk; fi
    ROOT_PART=${part}2

    report "creating file systems"
    mkfs.fat -F 32 -n ESP "${part}1"
    case $OS_FILESYSTEM in
        btrfs) mkfs.btrfs -f -q -L root "$ROOT_PART" ;;
        ext4) mkfs.ext4 -F -q -L root "$ROOT_PART" ;;
        xfs) mkfs.xfs -f -q -L root "$ROOT_PART" ;;
        *) die "unsupported file system $OS_FILESYSTEM" ;;
    esac
    # udev probes the new partitions while mkfs writes them; mkfs.xfs writes
    # past the page cache, so a probe can leave stale blocks there that hide
    # the new file system from mount's detection. Drop them, name the type.
    udevadm settle
    blockdev --flushbufs "$ROOT_PART"
    mount -t "$OS_FILESYSTEM" "$ROOT_PART" /mnt
    mount --mkdir -t vfat -o umask=0077 "${part}1" "/mnt$esp_dir"
    ROOT_UUID=$(blkid -s UUID -o value "$ROOT_PART")
}

# scratch_dir NAME: print an empty directory on a fresh tmpfs. Installation
# tools go there rather than into the live system's small writable overlay.
scratch_dir() {
    local dir=/run/primer/$1
    mount --mkdir -t tmpfs -o mode=0755 "primer-$1" "$dir"
    echo "$dir"
}

# write_file PATH CONTENT...: write the CONTENT lines to /mnt/PATH.
write_file() {
    local path=/mnt$1
    shift
    mkdir -p "${path%/*}"
    printf '%s\n' "$@" >"$path"
}

# set_timezone: point /etc/localtime of the installed system at OS_TIMEZONE.
set_timezone() {
    [[ -e /mnt/usr/share/zoneinfo/$OS_TIMEZONE ]] || die "unknown timezone $OS_TIMEZONE"
    ln -sf "../usr/share/zoneinfo/$OS_TIMEZONE" /mnt/etc/localtime
}

# networkd_dhcp: DHCP on every wired interface with systemd-networkd.
networkd_dhcp() {
    write_file /etc/systemd/network/20-wired.network \
        '[Match]' 'Type=ether' '' '[Network]' 'DHCP=yes'
}

# authorized_keys HOME KEY...: write KEYs to HOME/.ssh/authorized_keys of
# the installed system.
authorized_keys() {
    local home=/mnt$1
    shift
    install -d -m 700 "$home/.ssh"
    printf '%s\n' "$@" >"$home/.ssh/authorized_keys"
    chmod 600 "$home/.ssh/authorized_keys"
}

# accounts: lock root's password and give it the profile's SSH keys; create
# the optional regular user (also without a password) with its own keys
# and, if configured, sudo without a password.
accounts() {
    authorized_keys /root "${OS_SSH_KEYS[@]}"
    arch-chroot /mnt usermod --password '*' root
    [[ -n $OS_USER ]] || return 0
    report "creating user $OS_USER"
    arch-chroot /mnt useradd --create-home --shell /bin/bash --password '*' "$OS_USER"
    authorized_keys "/home/$OS_USER" "${OS_USER_SSH_KEYS[@]}"
    arch-chroot /mnt chown -R "$OS_USER:" "/home/$OS_USER/.ssh"
    if [[ -n $OS_USER_SUDO ]]; then
        # sudo ignores files in sudoers.d whose names contain a dot.
        write_file /etc/sudoers.d/primer-user "$OS_USER ALL=(ALL:ALL) NOPASSWD: ALL"
        chmod 440 /mnt/etc/sudoers.d/primer-user
    fi
}

# check_boot_entries ESP_DIR: fail unless a boot loader entry was written.
check_boot_entries() {
    compgen -G "/mnt$1/loader/entries/*.conf" >/dev/null ||
        die "no boot loader entry in $1/loader/entries; the system would not boot"
}
