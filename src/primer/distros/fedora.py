"""Fedora, installed with dnf from Fedora's own container image.

The live system has no dnf, so the installer unpacks the official Fedora
container image into a separate directory and runs its dnf with
`--installroot`: the packages, repositories and keys are Fedora's own.
`primer fetch-assets` downloads that image (pinned to the newest release,
checked against Fedora's CHECKSUM file) and keeps its one file-system layer
as rootfs.tar.gz.
"""

from __future__ import annotations

import json
import re
import shutil
import tarfile
import tempfile
from pathlib import Path
from typing import IO, Any

from .. import Error, download
from . import common

DEFAULT_SOURCE = "https://dl.fedoraproject.org/pub/fedora/linux/releases/"
ROOTFS = "rootfs.tar.gz"
ASSETS = [ROOTFS]

INSTALLER = Path(__file__).with_name("fedora.sh")

PROFILE_SETTINGS: dict[str, tuple[type, Any]] = {
    **common.SETTINGS,
    "release": (int, None),
}

PACKAGE_RE = re.compile(r"^@?[A-Za-z0-9][A-Za-z0-9._+-]*$")


def validate_profile(settings: dict) -> dict:
    """Check the values of a profile whose types and defaults are already applied."""
    release = settings["release"]
    if release is not None and (isinstance(release, bool) or release < 1):
        raise ValueError(f"invalid release {release!r}; use a number such as 44")
    return common.validate(settings, PACKAGE_RE)


def langpack(locale: str) -> list[str]:
    """Return the glibc language pack that provides LOCALE, if it needs one."""
    language = re.split(r"[_.@]", locale, maxsplit=1)[0]
    return [] if language in ("C", "POSIX") else [f"glibc-langpack-{language}"]


def installer_vars(machine, settings: dict) -> dict:
    """Return the installer variables for a Fedora install."""
    packages = [*langpack(settings["locale"]), *common.system_packages(settings)]
    return {
        **common.installer_vars(machine, settings, packages),
        "FEDORA_RELEASE": settings["release"] or "",
    }


def fetch_assets(dest: Path, force: bool = False) -> None:
    """Download the root filesystem of the latest Fedora release into DEST."""
    rootfs = dest / ROOTFS
    if rootfs.exists() and not force:
        print(f"  have  {rootfs}")
        return
    release = max(
        map(int, re.findall(r'href="(\d+)/"', download.read_text(DEFAULT_SOURCE)))
    )
    images = f"{DEFAULT_SOURCE}{release}/Container/x86_64/images/"
    listing = download.read_text(images)
    image = _one(
        rf'href="(Fedora-Container-Base-Generic-{release}-[\d.]+\.x86_64\.oci\.tar\.xz)"',
        listing,
        images,
    )
    checksums = _one(
        rf'href="(Fedora-Container-{release}-[\d.]+-x86_64-CHECKSUM)"', listing, images
    )
    print(f"Fedora {release} container image from {images}")
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        oci = Path(tmp) / image
        download.fetch(images + image, oci)
        expected = re.search(
            rf"^SHA256 \({re.escape(image)}\) = ([0-9a-f]{{64}})$",
            download.read_text(images + checksums),
            re.MULTILINE,
        )
        if not expected or download.file_digest(oci, "sha256") != expected[1]:
            raise Error(f"{image} does not match {checksums}")
        _extract_layer(oci, Path(tmp) / ROOTFS)
        dest.mkdir(mode=0o700, parents=True, exist_ok=True)
        (Path(tmp) / ROOTFS).replace(rootfs)
    print(f"  saved {rootfs}")


def _one(pattern: str, listing: str, url: str) -> str:
    found = sorted(set(re.findall(pattern, listing)))
    if not found:
        raise Error(f"no Fedora container image found at {url}")
    return found[-1]


def _extract_layer(oci: Path, dest: Path) -> None:
    """Write the single file-system layer of the OCI archive OCI to DEST."""
    with tarfile.open(oci, "r:xz") as tar:

        def member(name: str) -> IO[bytes]:
            try:
                f = tar.extractfile(name)
            except KeyError:
                f = None
            if f is None:
                raise Error(f"{oci.name}: {name} is missing")
            return f

        def blob(digest: str) -> IO[bytes]:
            return member("blobs/" + digest.replace(":", "/", 1))

        index = json.load(member("index.json"))
        manifest = json.load(blob(index["manifests"][0]["digest"]))
        layers = manifest["layers"]
        if len(layers) != 1 or not layers[0]["mediaType"].endswith("tar+gzip"):
            raise Error(f"{oci.name}: expected one gzip-compressed layer")
        with blob(layers[0]["digest"]) as src, open(dest, "wb") as out:
            shutil.copyfileobj(src, out, 1 << 20)
    if "sha256:" + download.file_digest(dest, "sha256") != layers[0]["digest"]:
        raise Error(f"{oci.name}: the layer does not match its digest")
