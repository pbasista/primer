# Debian installation with debootstrap.
# Called as: distro_install DISK   (DISK verified by primer_main)
#
# Result: systemd-boot on the EFI system partition (mounted on /boot/efi),
# DHCP on all wired NICs via systemd-networkd, sshd with the profile's keys
# for root and, if configured, for a regular user (neither has a password).

DEBIAN_KEYRING=/usr/share/keyrings/debian-archive-keyring.gpg
DEBIAN_SECURITY=http://security.debian.org/debian-security

# apt_install PACKAGE...: install with the installed system's apt.
apt_install() {
    arch-chroot /mnt env DEBIAN_FRONTEND=noninteractive \
        apt-get install --yes --quiet "$@"
}

# debootstrap_base: install the base system with debootstrap, which runs
# from a separate Arch Linux root (pacstrap) that also has Debian's keyring.
debootstrap_base() {
    local tools
    report "preparing debootstrap"
    tools=$(scratch_dir debian-tools)
    pacstrap "$tools" debootstrap debian-archive-keyring binutils coreutils \
        findutils gawk grep gzip sed tar util-linux xz zstd
    mount --mkdir --rbind --make-rslave /mnt "$tools/target"
    report "installing the Debian base system (debootstrap $DEBIAN_RELEASE)"
    arch-chroot "$tools" debootstrap --arch=amd64 --keyring="$DEBIAN_KEYRING" \
        --components=main,non-free-firmware "$DEBIAN_RELEASE" /target "$DEBIAN_MIRROR"
    umount -R "$tools/target"
    umount -R "$tools"
}

# apt_sources: the release's code name, its updates and security updates.
apt_sources() {
    local codename
    codename=$(sed -n 's/^Codename: //p' /mnt/var/lib/apt/lists/*_Release | head -n 1)
    [[ -n $codename ]] || die "cannot determine the code name of release $DEBIAN_RELEASE"
    rm -f /mnt/etc/apt/sources.list
    local entry=(
        'Types: deb'
        "URIs: $DEBIAN_MIRROR"
        "Suites: $codename$([[ $codename == sid ]] || echo " $codename-updates")"
        'Components: main non-free-firmware'
        "Signed-By: $DEBIAN_KEYRING"
    )
    if [[ $codename != sid ]]; then
        entry+=(
            ''
            'Types: deb'
            "URIs: $DEBIAN_SECURITY"
            "Suites: $codename-security"
            'Components: main non-free-firmware'
            "Signed-By: $DEBIAN_KEYRING"
        )
    fi
    write_file /etc/apt/sources.list.d/debian.sources "${entry[@]}"
}

# keyboard: /etc/default/keyboard for console-setup, translated from the
# console keymap OS_KEYMAP with systemd's table.
keyboard() {
    local _ layout model variant options
    read -r _ layout model variant options < <(
        awk -v k="$OS_KEYMAP" '$1 == k { print; exit }' /mnt/usr/share/systemd/kbd-model-map
    ) || true
    [[ -n $layout ]] || die "keymap $OS_KEYMAP is not in /usr/share/systemd/kbd-model-map"
    [[ $variant == - ]] && variant=
    [[ $options == - ]] && options=
    write_file /etc/default/keyboard \
        "XKBMODEL=\"$model\"" \
        "XKBLAYOUT=\"$layout\"" \
        "XKBVARIANT=\"$variant\"" \
        "XKBOPTIONS=\"$options\"" \
        'BACKSPACE="guess"'
}

distro_install() {
    local disk=$1

    live_ready
    partition_disk "$disk" /boot/efi
    debootstrap_base

    report "configuring the system"
    apt_sources
    genfstab -U /mnt >/mnt/etc/fstab
    write_file /etc/hostname "$OS_HOSTNAME"
    write_file /etc/hosts \
        '127.0.0.1 localhost' \
        "127.0.1.1 $OS_HOSTNAME" \
        '::1 localhost ip6-localhost ip6-loopback' \
        'ff02::1 ip6-allnodes' \
        'ff02::2 ip6-allrouters'
    set_timezone
    write_file /etc/timezone "$OS_TIMEZONE"
    write_file /etc/default/locale "LANG=$OS_LOCALE"
    keyboard
    networkd_dhcp
    # Read by kernel-install when the kernel is installed; without it, the
    # boot entry would get the live system's kernel command line.
    write_file /etc/kernel/cmdline "root=UUID=$ROOT_UUID ro"
    # No service starts inside the chroot.
    write_file /usr/sbin/policy-rc.d '#!/bin/sh' 'exit 101'
    chmod 755 /mnt/usr/sbin/policy-rc.d

    report "installing packages (apt)"
    arch-chroot /mnt apt-get update --quiet
    apt_install locales console-setup openssh-server systemd-resolved "${OS_PACKAGES[@]}"
    printf '%s %s\n' "$OS_LOCALE" "${OS_LOCALE##*.}" >>/mnt/etc/locale.gen
    arch-chroot /mnt locale-gen
    accounts
    arch-chroot /mnt systemctl enable systemd-networkd systemd-resolved ssh

    report "installing the kernel and the boot loader"
    apt_install systemd-boot
    apt_install linux-image-amd64 firmware-linux firmware-realtek
    check_boot_entries /boot/efi

    arch-chroot /mnt apt-get clean
    rm /mnt/usr/sbin/policy-rc.d
    ln -sf ../run/systemd/resolve/stub-resolv.conf /mnt/etc/resolv.conf
    sync
    umount -R /mnt
}
