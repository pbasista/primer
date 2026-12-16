import ipaddress
import logging
import stat
from pathlib import Path

from primer import dnsmasq


def test_relay_replaces_the_dnsmasq_prefix_with_a_short_name(caplog):
    caplog.set_level(logging.DEBUG)
    seen = []
    for line in (
        "dnsmasq-dhcp[1234]: 1234567890 PXE(eth0) 02:00:00:00:00:02 proxy\n",
        "dnsmasq-dhcp[1234]: 1234567890 bootfile name: snponly.efi\n",
        "dnsmasq-dhcp[1234]: DHCP, proxy on subnet 192.0.2.0\n",
        "dnsmasq-tftp[1234]: sent /tmp/tftp/snponly.efi to 192.0.2.235\n",
        "dnsmasq[1234]: started, version 2.93 DNS disabled\n",
        "dnsmasq: bad option at line 3 of /tmp/dnsmasq.conf\n",
        "sudo: a password is required\n",
    ):
        dnsmasq.relay(line, lambda *args: seen.append(args))
    records = [(r.name, r.levelname, r.getMessage()) for r in caplog.records]
    assert records == [
        ("dhcp", "INFO", "1234567890 PXE(eth0) 02:00:00:00:00:02 proxy"),
        # log-dhcp's details of a packet are shown only with -v.
        ("dhcp", "DEBUG", "1234567890 bootfile name: snponly.efi"),
        ("dhcp", "INFO", "DHCP, proxy on subnet 192.0.2.0"),
        ("tftp", "INFO", "sent /tmp/tftp/snponly.efi to 192.0.2.235"),
        ("dnsmasq", "INFO", "started, version 2.93 DNS disabled"),
        ("dnsmasq", "INFO", "bad option at line 3 of /tmp/dnsmasq.conf"),
        ("dnsmasq", "INFO", "sudo: a password is required"),
    ]
    assert seen == [(name, message) for name, _, message in records]


def test_tftp_root_lets_ipxe_chain_the_boot_script_without_proxydhcp(tmp_path: Path):
    ipxe = tmp_path / "snponly.efi"
    ipxe.write_bytes(b"MZ")
    ipxe.chmod(0o600)
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    url = "http://192.0.2.169:8080/boot.ipxe"
    dnsmasq.Dnsmasq(
        runtime, "eth0", ipaddress.IPv4Interface("192.0.2.169/24"), url, ipxe
    )
    tftp = runtime / "tftp"
    script = (tftp / "autoexec.ipxe").read_text().splitlines()
    assert script[0] == "#!ipxe"
    # A bounded download: a blocked port ends in a hint, not a long wait.
    fetch = next(line for line in script if line.startswith("imgfetch "))
    assert "--timeout " in fetch and url in fetch
    assert any("TCP 8080" in line for line in script if line.startswith("echo "))
    # dnsmasq serves TFTP after dropping root, as an unrelated user.
    for name in ("snponly.efi", "autoexec.ipxe"):
        assert (tftp / name).stat().st_mode & stat.S_IROTH
