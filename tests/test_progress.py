import logging

import pytest

from primer.progress import BootWatch

MAC = "02:00:00:00:00:01"
IP = "192.0.2.111"

# dnsmasq's output for one network boot, as `primer serve` receives it.
PROXY = [
    ("dhcp", f"899520373 PXE(br0) {MAC} proxy"),
    ("dhcp", "899520373 broadcast response"),
]
BOOT_FILE = [
    ("dhcp", f"3345213986 PXE(br0) {MAC} proxy"),
    ("dhcp", "3345213986 bootfile name: snponly.efi"),
]
BOOT_LOADER = [
    ("tftp", f"error 8 User aborted the transfer received from {IP}"),
    ("tftp", f"failed sending /tmp/primer-x/tftp/snponly.efi to {IP}"),
    ("tftp", f"sent /tmp/primer-x/tftp/snponly.efi to {IP}"),
]
AUTOEXEC = [("tftp", f"sent /tmp/primer-x/tftp/autoexec.ipxe to {IP}")]


class Clock:
    def __init__(self):
        self.time = 1000.0

    def __call__(self) -> float:
        return self.time


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def watch(clock):
    return BootWatch(8080, clock)


def feed(watch: BootWatch, *steps) -> None:
    for step in steps:
        for facility, message in step:
            watch.dnsmasq(facility, message)


def warnings_after(watch: BootWatch, seconds: float, caplog) -> list[str]:
    caplog.clear()
    watch.now.time += seconds
    with caplog.at_level(logging.WARNING, logger="primer"):
        watch.check()
    return [r.getMessage() for r in caplog.records]


def test_complete_boot_gives_no_warning(watch, caplog):
    feed(watch, PROXY, BOOT_FILE, BOOT_LOADER, AUTOEXEC)
    watch.boot_script(IP)
    assert warnings_after(watch, 60, caplog) == []


@pytest.mark.parametrize(
    ("steps", "client", "port"),
    [
        pytest.param([PROXY], MAC, "UDP 4011", id="no boot file request"),
        pytest.param([PROXY, BOOT_FILE], MAC, "UDP 69", id="no TFTP download"),
        pytest.param(
            [PROXY, BOOT_FILE, BOOT_LOADER, AUTOEXEC],
            IP,
            "TCP 8080",
            id="no boot script",
        ),
    ],
)
def test_stalled_boot_names_the_blocked_port_once(watch, caplog, steps, client, port):
    feed(watch, *steps)
    assert warnings_after(watch, 19, caplog) == []
    (warning,) = warnings_after(watch, 2, caplog)
    assert warning.startswith(client) and port in warning
    assert warnings_after(watch, 60, caplog) == []


def test_ipxe_that_does_not_start_suggests_secure_boot(watch, caplog):
    feed(watch, PROXY, BOOT_FILE, BOOT_LOADER)
    (warning,) = warnings_after(watch, 31, caplog)
    assert warning.startswith(IP) and "Secure Boot" in warning


def test_repeated_proxy_answers_keep_the_first_deadline(watch, clock, caplog):
    feed(watch, PROXY)
    clock.time += 15
    feed(watch, PROXY)  # the firmware asks again
    (warning,) = warnings_after(watch, 6, caplog)
    assert "UDP 4011" in warning
