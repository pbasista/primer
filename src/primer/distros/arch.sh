# Arch Linux installation with pacstrap.
# Called as: distro_install DISK   (DISK verified by primer_main)
#
# Result: systemd-boot on the EFI system partition (mounted on /boot), DHCP
# on all wired NICs via systemd-networkd, sshd with the profile's keys for
# root and, if configured, for a regular user (neither has a password).

distro_install() {
    local disk=$1

    live_ready
    if [[ -n $ARCH_MIRROR ]]; then
        printf 'Server = %s\n' "$ARCH_MIRROR" >/etc/pacman.d/mirrorlist
    fi
    partition_disk "$disk" /boot

    report "installing packages (pacstrap)"
    pacstrap -K /mnt base linux linux-firmware openssh "${OS_PACKAGES[@]}"
    genfstab -U /mnt >>/mnt/etc/fstab

    report "configuring the system"
    write_file /etc/hostname "$OS_HOSTNAME"
    set_timezone
    printf '%s %s\n' "$OS_LOCALE" "${OS_LOCALE##*.}" >>/mnt/etc/locale.gen
    write_file /etc/locale.conf "LANG=$OS_LOCALE"
    write_file /etc/vconsole.conf "KEYMAP=$OS_KEYMAP"
    networkd_dhcp
    arch-chroot /mnt locale-gen
    accounts
    arch-chroot /mnt systemctl enable systemd-networkd systemd-resolved systemd-timesyncd sshd
    ln -sf ../run/systemd/resolve/stub-resolv.conf /mnt/etc/resolv.conf

    report "installing the boot loader"
    arch-chroot /mnt bootctl install
    write_file /boot/loader/loader.conf 'default arch.conf' 'timeout 3'
    write_file /boot/loader/entries/arch.conf \
        'title   Arch Linux' \
        'linux   /vmlinuz-linux' \
        'initrd  /initramfs-linux.img' \
        "options root=UUID=$ROOT_UUID rw"

    sync
    umount -R /mnt
}
