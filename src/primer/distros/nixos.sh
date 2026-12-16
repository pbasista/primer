# NixOS installation with nixos-install.
# Called as: distro_install DISK   (DISK verified by primer_main)
#
# Result: the configuration.nix that primer generated from the profile, with
# systemd-boot on the EFI system partition (mounted on /boot), DHCP on all
# NICs, sshd with the profile's keys for root and, if configured, for a
# regular user (neither has a password), subscribed to the NixOS channel
# of the profile's release.

# install_nix: Nix from the binary tarball, with the new system's /nix as
# its store: nothing is downloaded twice and nothing fills the live system's
# memory. Sets NIX to the store path of Nix.
install_nix() {
    local tarball
    report "installing Nix"
    tarball=$(scratch_dir nix-tarball)
    curl --fail --silent --show-error --retry 5 "${PRIMER_ASSETS}nix.tar.xz" |
        tar -xJ -C "$tarball"
    # Root in the live system has no build users.
    mkdir -p /etc/nix /mnt/nix /nix
    echo 'build-users-group =' >/etc/nix/nix.conf
    mount --bind /mnt/nix /nix
    mkdir -p /nix/store /nix/var/nix
    cp -a "$tarball"/*/store/. /nix/store/
    NIX=$(sed -n 's/^nix="\(.*\)"$/\1/p' "$tarball"/*/install)
    "$NIX/bin/nix-store" --load-db <"$tarball"/*/.reginfo
    umount "$tarball"
}

distro_install() {
    local disk=$1 tools

    live_ready
    partition_disk "$disk" /boot
    install_nix
    export PATH=$NIX/bin:$PATH NIX_SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt

    report "downloading the NixOS $NIXOS_RELEASE channel"
    nix-channel --add "https://channels.nixos.org/nixos-$NIXOS_RELEASE" nixos
    nix-channel --update nixos
    export NIX_PATH=nixpkgs=/nix/var/nix/profiles/per-user/root/channels/nixos
    tools=$(nix-build '<nixpkgs>' --attr nixos-install-tools --no-out-link)

    report "configuring the system"
    "$tools/bin/nixos-generate-config" --root /mnt
    printf '%s' "$NIXOS_CONFIGURATION" >/mnt/etc/nixos/configuration.nix

    report "installing NixOS (nixos-install)"
    "$tools/bin/nixos-install" --root /mnt --no-root-passwd
    install -D -m 644 /root/.nix-channels /mnt/root/.nix-channels
    check_boot_entries /boot
    # Nix itself and nixos-install were only needed for the installation.
    nix-store --gc >/dev/null

    sync
    umount /nix
    umount -R /mnt
}
