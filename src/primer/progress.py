"""Follow each network boot and say where it stopped.

A network boot is four request-and-answer steps, each on its own port (see
the README's "How it works"). dnsmasq's log and primer's HTTP server show
each step's answer; a target that got an answer but never makes the next
request has usually run into the serving computer's firewall. Such a boot
looks, from the serving computer, just like no boot at all, so BootWatch
logs a warning naming the step and the port.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable

log = logging.getLogger("primer")

# How long a target may take from one answer to its next request. Real
# firmware takes up to a few seconds per step (it waits for more DHCP
# offers, for example); iPXE gives up on the boot script after 15 seconds.
STEP_TIMEOUT = 20.0
IPXE_START_TIMEOUT = 30.0

PROXY_ANSWER = re.compile(
    r"(\d+) PXE\(\S+\) (?:\S+ )?((?:[0-9a-f]{2}:){5}[0-9a-f]{2}) proxy$"
)
BOOT_FILE_NAMED = re.compile(r"(\d+) bootfile name: \S+$")
TFTP_SENT = re.compile(r"sent \S*/(snponly\.efi|autoexec\.ipxe) to (\S+)$")


class BootWatch:
    """Expectations of each target's next request, and warnings when they fail."""

    def __init__(self, http_port: int, now: Callable[[], float] = time.monotonic):
        """Watch the boots served by an HTTP server on HTTP_PORT."""
        self.http_port = http_port
        self.now = now
        self.lock = threading.Lock()
        self.macs_by_xid: dict[str, str] = {}
        # (step, client) -> deadline; client is a MAC or an IP address.
        self.pending: dict[tuple[str, str], float] = {}

    # Events

    def dnsmasq(self, facility: str, message: str) -> None:
        """Take note of a line of dnsmasq output."""
        with self.lock:
            if facility == "dhcp":
                self._dhcp(message)
            elif facility == "tftp" and (m := TFTP_SENT.search(message)):
                self._tftp_sent(m[1], m[2])

    def boot_script(self, client: str) -> None:
        """Take note that CLIENT requested the boot script over HTTP."""
        with self.lock:
            self.pending.pop(("boot script", client), None)

    def _dhcp(self, message: str) -> None:
        if m := PROXY_ANSWER.fullmatch(message):
            self.macs_by_xid[m[1]] = m[2]
            self.pending.setdefault(("boot file", m[2]), self.now() + STEP_TIMEOUT)
        elif (m := BOOT_FILE_NAMED.fullmatch(message)) and m[1] in self.macs_by_xid:
            mac = self.macs_by_xid.pop(m[1])
            self.pending.pop(("boot file", mac), None)
            self.pending[("boot loader", mac)] = self.now() + STEP_TIMEOUT

    def _tftp_sent(self, name: str, client: str) -> None:
        if name == "snponly.efi":
            # TFTP shows the client's address, not its MAC: the download
            # answers whichever target was last told the file name.
            named = [key for key in self.pending if key[0] == "boot loader"]
            for key in sorted(named, key=self.pending.__getitem__)[:1]:
                del self.pending[key]
            self.pending[("ipxe", client)] = self.now() + IPXE_START_TIMEOUT
        else:
            self.pending.pop(("ipxe", client), None)
            self.pending[("boot script", client)] = self.now() + STEP_TIMEOUT

    # Warnings

    def check(self) -> None:
        """Log a warning for every expected request that is overdue."""
        with self.lock:
            now = self.now()
            overdue = [key for key, deadline in self.pending.items() if deadline <= now]
            for key in overdue:
                del self.pending[key]
        for step, client in overdue:
            log.warning("%s", self.warning(step, client))

    def warning(self, step: str, client: str) -> str:
        """Return the warning for CLIENT not taking STEP in time."""
        if step == "boot file":
            return (
                f"{client} got the ProxyDHCP answer but did not ask for the boot "
                f"file within {STEP_TIMEOUT:.0f} s: UDP 4011 may be blocked by the "
                "firewall, or the machine does not boot in UEFI mode"
            )
        if step == "boot loader":
            return (
                f"{client} did not download the boot loader within "
                f"{STEP_TIMEOUT:.0f} s of being told its name: UDP 69 (TFTP) may be "
                "blocked by the firewall"
            )
        if step == "ipxe":
            return (
                f"{client} did not start the iPXE boot loader within "
                f"{IPXE_START_TIMEOUT:.0f} s of downloading it: Secure Boot may be "
                "enabled in its firmware"
            )
        return (
            f"{client} did not request the boot script within {STEP_TIMEOUT:.0f} s "
            f"of starting iPXE: TCP {self.http_port} (HTTP) may be blocked by the "
            "firewall"
        )

    def run(self, stop: threading.Event) -> None:
        """Check once a second until STOP is set."""
        while not stop.wait(1):
            self.check()
