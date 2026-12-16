# Fedora installation with dnf.
# Called as: distro_install DISK   (DISK verified by primer_main)
#
# Result: the @core package group, systemd-boot on the EFI system partition
# (mounted on /boot), DHCP on all wired NICs via systemd-networkd (instead of
# NetworkManager), firewalld, SELinux (enforcing), sshd with the profile's
# keys for root and, if configured, for a regular user (neither has a
# password).

# dnf_bootstrap: install the base system with the dnf of Fedora's container
# image, unpacked into a separate directory.
dnf_bootstrap() {
    local tools release
    report "unpacking Fedora's container image"
    tools=$(scratch_dir fedora-tools)
    curl --fail --silent --show-error --retry 5 "${PRIMER_ASSETS}rootfs.tar.gz" |
        tar -xz -C "$tools"
    release=${FEDORA_RELEASE:-$(. "$tools/etc/os-release" && echo "$VERSION_ID")}

    report "installing Fedora $release packages (dnf)"
    # Package scripts run chrooted into the new system and need these.
    mount --mkdir -t proc proc /mnt/proc
    mount --mkdir --rbind --make-rslave /sys /mnt/sys
    mount --mkdir --rbind --make-rslave /dev /mnt/dev
    mount --mkdir --rbind --make-rslave /mnt "$tools/mnt"
    arch-chroot "$tools" dnf5 --assumeyes --installroot=/mnt --use-host-config \
        --releasever="$release" --setopt=install_weak_deps=True --setopt=tsflags= \
        --exclude=NetworkManager \
        install @core systemd-networkd systemd-boot-unsigned kbd-legacy "${OS_PACKAGES[@]}"
    umount -R "$tools/mnt" /mnt/proc /mnt/sys /mnt/dev
    umount -R "$tools"
}

distro_install() {
    local disk=$1

    live_ready
    partition_disk "$disk" /boot

    # Written first: the package scripts read them (the kernel's for the
    # boot entry, which would otherwise get the live system's command line).
    write_file /etc/hostname "$OS_HOSTNAME"
    write_file /etc/locale.conf "LANG=$OS_LOCALE"
    write_file /etc/vconsole.conf "KEYMAP=$OS_KEYMAP"
    write_file /etc/kernel/cmdline "root=UUID=$ROOT_UUID ro"
    systemd-machine-id-setup --root=/mnt
    genfstab -U /mnt >/mnt/etc/fstab

    dnf_bootstrap

    report "installing the boot loader and the kernel"
    arch-chroot /mnt bootctl install
    arch-chroot /mnt dnf5 --assumeyes install kernel
    check_boot_entries /boot

    report "configuring the system"
    set_timezone
    networkd_dhcp
    accounts
    arch-chroot /mnt systemctl enable systemd-networkd systemd-resolved sshd
    ln -sf ../run/systemd/resolve/stub-resolv.conf /mnt/etc/resolv.conf
    arch-chroot /mnt dnf5 clean all
    # The live system runs without SELinux, so nothing has a label yet, and
    # an enforcing system with unlabeled files does not even start systemd.
    report "labeling the files for SELinux"
    arch-chroot /mnt setfiles -F -e /boot -e /dev -e /proc -e /run -e /sys -e /tmp \
        /etc/selinux/targeted/contexts/files/file_contexts /

    sync
    umount -R /mnt
}
