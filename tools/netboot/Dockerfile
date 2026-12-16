# The netboot test's machine room: an x86-64 UEFI virtual machine (QEMU with
# OVMF) on a bridge, the LAN's DHCP server, and what `primer serve` needs.
# QEMU emulates x86-64 on other architectures, only slower.
FROM debian:trixie
RUN apt-get update \
    && apt-get install --yes --no-install-recommends \
        ca-certificates dnsmasq iproute2 nftables ovmf python3 qemu-system-x86 \
    && rm -rf /var/lib/apt/lists/*
ADD https://boot.ipxe.org/x86_64-efi/snponly.efi /opt/ipxe/snponly.efi
