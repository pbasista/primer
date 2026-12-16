#!/usr/bin/env python3
"""Test primer's network boot with a virtual machine, in about a minute.

Each scenario starts `primer serve` from this checkout and an x86-64 UEFI
virtual machine that boots from the network: the firmware's DHCP request,
the ProxyDHCP answer, the boot file request on UDP 4011, the TFTP download
of iPXE, the boot script over HTTP and primer's boot decision. Nothing is
installed; a scenario ends at that decision, and takes seconds (scenarios
with a blocked firewall port wait for primer's warning, about 30 seconds).
The full installation of every distribution is far slower and needs
the downloads; this covers what changes in primer most of the time.

Everything runs in a privileged Docker container (tools/netboot/), which
is the serving computer: it has its own bridge with the machine, the LAN's
DHCP server in a network namespace, and its own firewall rules. /dev/kvm
is used where the host has it; without it QEMU emulates the machine.

Usage:
    tools/netboot_test.py                    # every scenario
    tools/netboot_test.py refuse authorize   # the named ones
    tools/netboot_test.py --out DIR          # keep primer's log and the
                                             # machine's screen and console
"""

from __future__ import annotations

import os
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IMAGE = "primer-netboot"


def main() -> int:
    """Build the image and play the scenarios in a container."""
    args = sys.argv[1:]
    if args[:1] in (["-h"], ["--help"]):
        print(__doc__)
        return 0
    subprocess.run(
        ["docker", "build", "--quiet", "--tag", IMAGE, str(ROOT / "tools" / "netboot")],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    command = ["docker", "run", "--rm", "--privileged"]
    command += ["--volume", f"{ROOT}:/src:ro"]
    if Path("/dev/kvm").exists() and platform.machine() == "x86_64":
        command += ["--device", "/dev/kvm"]
    if "--out" in args:
        i = args.index("--out")
        out = Path(args[i + 1]).resolve()
        out.mkdir(parents=True, exist_ok=True)
        command += [
            "--volume",
            f"{out}:/out",
            "--env",
            f"OUT_OWNER={os.getuid()}:{os.getgid()}",
        ]
        args = [*args[:i], "--out", "/out", *args[i + 2 :]]
    command += [IMAGE, "python3", "/src/tools/netboot/scenario.py", *args]
    return subprocess.run(command, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
