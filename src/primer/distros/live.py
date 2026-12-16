"""The Arch Linux live system every installation runs in.

Whatever the profile's distribution, the target boots the official archiso
live image exactly like Arch's own netboot: iPXE loads the archiso kernel
and initramfs over HTTP, the initramfs hook archiso_pxe_http downloads
airootfs.sfs from `archiso_http_srv` (checked against its sha512 and Arch's
CMS signature), and the live system's root autologin runs the URL in
`script=` (releng's .automated_script.sh). The installer script then
partitions the disk and installs the distribution with that distribution's
own tools (pacstrap, debootstrap, dnf, nixos-install).

Its files are kept in <assets_dir>/arch/ and served below /assets/arch/.
"""

from __future__ import annotations

import re
from pathlib import Path

from .. import Error, download

DIRECTORY = "arch"
DEFAULT_SOURCE = "https://geo.mirror.pkgbuild.com/iso/latest/"

KERNEL = "arch/boot/x86_64/vmlinuz-linux"
INITRD = "arch/boot/x86_64/initramfs-linux.img"
ROOT_IMAGE = "arch/x86_64/airootfs.sfs"
ROOT_IMAGE_SHA512 = "arch/x86_64/airootfs.sha512"
ASSETS = [KERNEL, INITRD, ROOT_IMAGE, ROOT_IMAGE_SHA512, ROOT_IMAGE + ".cms.sig"]


def fetch_assets(dest: Path, source: str | None = None, force: bool = False) -> None:
    """Download the live system from one release of SOURCE into DEST."""
    source = source or DEFAULT_SOURCE
    if not source.endswith("/"):
        source += "/"
    if source.endswith("/latest/"):
        # Pin one release so kernel, initramfs and root image cannot come
        # from different releases if 'latest' moves during the download.
        listing = download.read_text(source)
        versions = sorted(
            set(re.findall(r"archlinux-(\d{4}\.\d{2}\.\d{2})-x86_64\.iso", listing))
        )
        if not versions:
            raise Error(f"cannot determine the current release from {source}")
        source = source.removesuffix("latest/") + versions[-1] + "/"
    print(f"Arch Linux live image from {source}")
    for rel in ASSETS:
        download.fetch(source + rel, dest / rel, force=force)
    _check_root_image(dest)


def _check_root_image(dest: Path) -> None:
    expected = (dest / ROOT_IMAGE_SHA512).read_text().split()
    if not expected or download.file_digest(dest / ROOT_IMAGE, "sha512") != expected[0]:
        raise Error(
            f"{ROOT_IMAGE} does not match {ROOT_IMAGE_SHA512}; "
            "run `primer fetch-assets --force`"
        )


def ipxe_boot(assets_url: str, installer_url: str) -> str:
    """Return the iPXE commands that boot the live system and its installer."""
    args = [
        "initrd=initramfs-linux.img",
        "archisobasedir=arch",
        f"archiso_http_srv={assets_url}",
        "checksum=y",
        "cms_verify=y",
        "ip=dhcp",
        "BOOTIF=01-${netX/mac:hexhyp}",  # iPXE fills in the NIC it booted from
        f"script={installer_url}",
        "console=ttyS0,115200",
        "console=tty0",
    ]
    return "\n".join(
        [
            f"kernel {assets_url}{KERNEL} {' '.join(args)}",
            f"initrd --name initramfs-linux.img {assets_url}{INITRD}",
            "boot",
        ]
    )
