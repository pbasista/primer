"""Tiny HTTP(S) download helper used by `primer fetch-assets`."""

from __future__ import annotations

import hashlib
import os
import shutil
import urllib.request
from pathlib import Path

from . import paths


def fetch(url: str, dest: Path, force: bool = False) -> None:
    """Download url to dest atomically; skip if dest exists unless force."""
    if dest.exists() and not force:
        print(f"  have  {dest}")
        return
    paths.make_dirs(dest.parent)
    tmp = dest.with_name(dest.name + ".part")
    print(f"  fetch {url}")
    with urllib.request.urlopen(url, timeout=60) as response, open(tmp, "wb") as f:
        shutil.copyfileobj(response, f, 1 << 20)
    os.replace(tmp, dest)
    print(f"  saved {dest}")


def read_text(url: str) -> str:
    """Return the body of URL as text."""
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.read().decode()


def file_digest(path: Path, algorithm: str) -> str:
    """Return the hex digest of a file, read in chunks."""
    with open(path, "rb") as f:
        return hashlib.file_digest(f, algorithm).hexdigest()
