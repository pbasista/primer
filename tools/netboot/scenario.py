"""Network-boot scenarios, run inside the primer-netboot container.

The container is the serving computer: `primer serve` runs on the bridge
br0 (10.77.0.2), next to the LAN's own DHCP server (10.77.0.1, in the
network namespace "lan") and an x86-64 UEFI virtual machine on tap0, which
boots from the network. Every scenario starts a fresh `primer serve` and a
fresh machine, waits until primer's log shows the expected lines in order,
and stops both. No scenario installs anything: they end at the boot
decision, which takes seconds with KVM and well under a minute without.

Usage: scenario.py [--out DIR] [SCENARIO...]   (default: all scenarios)
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

SRC = Path("/src/src")
UUID = "11111111-2222-4333-8444-555555555555"
MAC = "02:00:00:00:00:01"
KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample netboot@test"
OVMF = Path("/usr/share/OVMF")
LIVE_ASSETS = [
    "arch/boot/x86_64/vmlinuz-linux",
    "arch/boot/x86_64/initramfs-linux.img",
    "arch/x86_64/airootfs.sfs",
    "arch/x86_64/airootfs.sha512",
    "arch/x86_64/airootfs.sfs.cms.sig",
]


@dataclass
class Scenario:
    """A network boot, the serving computer's firewall, what primer must log."""

    name: str
    description: str
    expect: list[str]  # regular expressions, in this order, in primer's log
    armed: bool = False
    # nft rules for the input chain of the serving computer
    firewall: list[str] = field(default_factory=list)
    timeout: float = 90


SCENARIOS = [
    Scenario(
        "refuse",
        "an unknown machine is declined at the boot decision",
        [
            rf"dhcp: .*PXE\(br0\) .*{MAC} proxy",
            r"tftp: sent .*/snponly\.efi to 10\.77\.0\.",
            r"tftp: sent .*/autoexec\.ipxe to 10\.77\.0\.",
            r"primer: boot from 10\.77\.0\.\d+ \(uuid='"
            + UUID
            + rf"' mac='{MAC.replace(':', '-')}'.*unknown machine",
        ],
    ),
    Scenario(
        "authorize",
        "an armed machine is authorized and loads the live system's kernel",
        [
            r"primer: boot_authorized vm ",
            r'"GET /assets/arch/arch/boot/x86_64/vmlinuz-linux',
        ],
        armed=True,
    ),
    Scenario(
        "block-http",
        "with TCP 8080 blocked, primer reports the blocked port",
        [
            r"primer: firewall: TCP 8080 .*blocked",
            r"tftp: sent .*/autoexec\.ipxe to 10\.77\.0\.",
            r"primer: 10\.77\.0\.\d+ .*did not request the boot script.*TCP 8080",
        ],
        firewall=["tcp dport 8080 drop"],
    ),
    Scenario(
        "block-pxe",
        "with UDP 4011 blocked, primer reports the blocked port",
        [
            r"primer: firewall: UDP 4011 .*blocked",
            rf"dhcp: .*PXE\(br0\) .*{MAC} proxy",
            rf"primer: {MAC} .*did not ask for the boot file.*UDP 4011",
        ],
        firewall=["udp dport 4011 drop"],
    ),
    Scenario(
        "block-tftp",
        "with UDP 69 blocked, primer reports the blocked port",
        [
            r"primer: firewall: UDP 69 .*blocked",
            rf"primer: {MAC} did not download the boot loader.*UDP 69",
        ],
        firewall=["udp dport 69 drop"],
    ),
]


# `ip netns exec` remounts /sys, which a container may not do.
IN_LAN = ("nsenter", "--net=/run/netns/lan")


def run(*command: str) -> None:
    """Run COMMAND; fail if it fails."""
    subprocess.run(command, check=True)


def setup_network() -> None:
    """Br0 for primer and the machine; the LAN's DHCP server in netns "lan"."""
    run(
        "ip",
        "link",
        "add",
        "br0",
        "type",
        "bridge",
        "stp_state",
        "0",
        "forward_delay",
        "0",
    )
    run("ip", "addr", "add", "10.77.0.2/24", "dev", "br0")
    run("ip", "link", "set", "br0", "up")
    run("ip", "netns", "add", "lan")
    run("ip", "link", "add", "veth-br", "type", "veth", "peer", "name", "veth-lan")
    run("ip", "link", "set", "veth-lan", "netns", "lan")
    run("ip", "link", "set", "veth-br", "master", "br0", "up")
    for command in (
        ["ip", "addr", "add", "10.77.0.1/24", "dev", "veth-lan"],
        ["ip", "link", "set", "veth-lan", "up"],
        ["ip", "link", "set", "lo", "up"],
    ):
        run(*IN_LAN, *command)
    run("ip", "tuntap", "add", "tap0", "mode", "tap")
    run("ip", "link", "set", "tap0", "master", "br0", "up")
    subprocess.Popen(
        [
            *IN_LAN,
            "dnsmasq",
            "--keep-in-foreground",
            "--port=0",
            "--interface=veth-lan",
            "--bind-interfaces",
            "--dhcp-range=10.77.0.100,10.77.0.150,1h",
            "--dhcp-option=3,10.77.0.1",
            "--dhcp-leasefile=/tmp/lan.leases",
            "--pid-file=",
            "--log-facility=/tmp/lan.log",
        ]
    )


def set_firewall(rules: list[str]) -> None:
    """Replace the serving computer's firewall with RULES on br0."""
    subprocess.run(["nft", "flush", "ruleset"], check=True)
    if rules:
        script = "table inet test {\n chain input {\n  type filter hook input priority 0; policy accept;\n"
        script += "".join(f"  iifname br0 {rule}\n" for rule in rules) + " }\n}\n"
        subprocess.run(["nft", "-f", "-"], input=script, text=True, check=True)


def write_config(work: Path, scenario: Scenario) -> Path:
    """Write primer.toml for SCENARIO, with its boot files, into WORK."""
    assets = work / "assets"
    (assets / "ipxe").mkdir(parents=True)
    shutil.copy("/opt/ipxe/snponly.efi", assets / "ipxe" / "snponly.efi")
    text = f'[server]\ninterface = "br0"\nassets_dir = "{assets}"\nstate_dir = "{work / "state"}"\n'
    if scenario.armed:
        # The machine is only authorized, not installed: the live system's
        # files only need to exist.
        for rel in LIVE_ASSETS:
            (assets / "arch" / rel).parent.mkdir(parents=True, exist_ok=True)
            (assets / "arch" / rel).write_bytes(b"")
        text += (
            f'[profiles.p]\ndistro = "arch"\nssh_authorized_keys = ["{KEY}"]\n'
            f'[machines.vm]\nuuid = "{UUID}"\nmac = ["{MAC}"]\nprofile = "p"\ndisk = "auto"\n'
        )
    path = work / "primer.toml"
    path.write_text(text)
    return path


def primer(config: Path, *args: str) -> subprocess.Popen:
    """Start primer with CONFIG and ARGS, its output in a pipe."""
    env = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONUNBUFFERED": "1"}
    return subprocess.Popen(
        [sys.executable, "-m", "primer", "-c", str(config), *args],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def machine(work: Path) -> subprocess.Popen:
    """Start the x86-64 UEFI machine that boots from the network on tap0."""
    vars_file = work / "vars.fd"
    shutil.copy(OVMF / "OVMF_VARS_4M.fd", vars_file)
    kvm = os.path.exists("/dev/kvm") and os.uname().machine == "x86_64"
    return subprocess.Popen(
        [
            "qemu-system-x86_64",
            "-machine",
            "q35",
            "-m",
            "512",
            *(
                ["-accel", "kvm", "-cpu", "host"]
                if kvm
                else ["-accel", "tcg", "-cpu", "max"]
            ),
            "-uuid",
            UUID,
            "-drive",
            f"if=pflash,format=raw,readonly=on,file={OVMF / 'OVMF_CODE_4M.fd'}",
            "-drive",
            f"if=pflash,format=raw,file={vars_file}",
            "-netdev",
            "tap,id=n0,ifname=tap0,script=no,downscript=no",
            "-device",
            f"virtio-net-pci,netdev=n0,mac={MAC},bootindex=1",
            "-display",
            "none",
            "-vga",
            "std",
            "-serial",
            f"file:{work / 'serial.log'}",
            "-qmp",
            f"unix:{work / 'qmp.sock'},server,nowait",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def screendump(work: Path, path: Path) -> None:
    """Save the machine's screen as PNG, for --out."""
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(str(work / "qmp.sock"))
            f = s.makefile("rw")
            f.readline()
            for command in (
                {"execute": "qmp_capabilities"},
                {
                    "execute": "screendump",
                    "arguments": {"filename": str(path), "format": "png"},
                },
            ):
                f.write(json.dumps(command) + "\n")
                f.flush()
                f.readline()
    except OSError:
        pass


class Run:
    """One scenario's `primer serve`, machine and the log lines seen so far."""

    def __init__(self, scenario: Scenario):
        """Prepare the firewall, configuration and authorization of SCENARIO."""
        self.scenario = scenario
        set_firewall(scenario.firewall)
        self.work = Path(tempfile.mkdtemp(prefix=f"netboot-{scenario.name}-"))
        self.config = write_config(self.work, scenario)
        if scenario.armed:
            primer(self.config, "arm", "vm").wait()
        self.log: list[str] = []
        self.lines: queue.Queue = queue.Queue()
        self.serve: subprocess.Popen | None = None
        self.vm: subprocess.Popen | None = None

    def play(self) -> str | None:
        """Start primer and the machine; return the first expectation not met."""
        deadline = time.monotonic() + self.scenario.timeout
        self.serve = primer(self.config, "serve", "-v")
        threading.Thread(target=self._pump, daemon=True).start()
        if not self._wait_for(r"primer: serving on ", deadline):
            return "primer serve did not start"
        self.vm = machine(self.work)
        for pattern in self.scenario.expect:
            if not self._wait_for(pattern, deadline):
                return pattern
        return None

    def stop(self, out: Path | None) -> None:
        """Stop the machine and primer; save what they left behind in OUT."""
        target = out / self.scenario.name if out is not None else None
        if target is not None:
            target.mkdir(parents=True, exist_ok=True)
        if self.vm is not None:
            if target is not None:
                screendump(self.work, target / "screen.png")
            self.vm.kill()
            self.vm.wait()
        if self.serve is not None:
            self.serve.send_signal(signal.SIGINT)  # Ctrl-C
            try:
                self.serve.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.serve.kill()
            while (line := self.lines.get()) is not None:
                self.log.append(line)
        if target is not None:
            (target / "primer.log").write_text("\n".join(self.log) + "\n")
            if (self.work / "serial.log").exists():
                shutil.copy(self.work / "serial.log", target / "serial.log")

    def _pump(self) -> None:
        assert self.serve is not None and self.serve.stdout is not None
        for line in self.serve.stdout:
            self.lines.put(line.rstrip("\n"))
        self.lines.put(None)

    def _wait_for(self, pattern: str, deadline: float) -> bool:
        while (left := deadline - time.monotonic()) > 0:
            try:
                line = self.lines.get(timeout=left)
            except queue.Empty:
                return False
            if line is None:
                return False
            self.log.append(line)
            if re.search(pattern, line):
                return True
        return False


def play(scenario: Scenario, out: Path | None) -> bool:
    """Play SCENARIO, print its result and return whether it passed."""
    start = time.monotonic()
    run = Run(scenario)
    try:
        missing = run.play()
    finally:
        elapsed = time.monotonic() - start
        run.stop(out)
    result = "PASS" if missing is None else "FAIL"
    print(f"{result} {scenario.name} ({elapsed:.0f} s): {scenario.description}")
    if missing is not None:
        print(f"     missing in primer's log: {missing}")
        for line in run.log[-40:]:
            print(f"     | {line}")
    sys.stdout.flush()
    return missing is None


def main() -> int:
    """Play the scenarios named on the command line, or all of them."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, help="save logs and screenshots here")
    parser.add_argument(
        "scenarios",
        nargs="*",
        metavar="SCENARIO",
        help=", ".join(s.name for s in SCENARIOS),
    )
    args = parser.parse_args()
    known = {s.name: s for s in SCENARIOS}
    unknown = [name for name in args.scenarios if name not in known]
    if unknown:
        parser.error(f"unknown scenario(s): {', '.join(unknown)}")
    setup_network()
    try:
        results = [play(known[name], args.out) for name in args.scenarios or known]
    finally:
        if args.out is not None and (owner := os.environ.get("OUT_OWNER")):
            subprocess.run(["chown", "-R", owner, str(args.out)], check=False)
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
