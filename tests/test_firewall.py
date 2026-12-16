from pathlib import Path

from primer import firewall

DATA = Path(__file__).with_name("data")
NFT = ("nft", "-j", "list", "ruleset")


def runner(outputs: dict[tuple[str, ...], str], root: bool = True, calls=None):
    """A command runner that knows the output of OUTPUTS and fails otherwise.

    Without ROOT, commands that need root fail. CALLS collects (command, root).
    """

    def run(command: list[str], as_root: bool) -> str | None:
        if calls is not None:
            calls.append((tuple(command), as_root))
        if as_root and not root:
            return None
        return outputs.get(tuple(command))

    return run


def states(findings) -> dict[int, str]:
    return {f.port.number: f.state for f in findings}


def check(outputs, tmp_path: Path, ufw_conf: str = "ENABLED=no\n", **kwargs):
    conf = tmp_path / "ufw.conf"
    conf.write_text(ufw_conf)
    return firewall.check("eth0", 8080, runner(outputs, **kwargs), conf)


# nftables


def test_default_arch_rule_set_blocks_everything(tmp_path):
    outputs = {NFT: (DATA / "nft-arch.json").read_text()}
    findings = check(outputs, tmp_path)
    assert states(findings) == {
        67: "blocked",
        4011: "blocked",
        69: "blocked",
        8080: "blocked",
    }
    assert "inet filter input" in findings[0].reason


def test_rules_from_the_readme_open_the_ports(tmp_path):
    outputs = {NFT: (DATA / "nft-arch-open.json").read_text()}
    assert set(states(check(outputs, tmp_path)).values()) == {"open"}


def test_rules_behind_jumps_and_unjudgeable_matches(tmp_path):
    # input: jump checks; checks: ip saddr 10.0.0.0/8 udp dport 4011 accept;
    # tcp dport 8000-9000 drop; return. The policy accepts.
    outputs = {NFT: (DATA / "nft-jumps.json").read_text()}
    assert states(check(outputs, tmp_path)) == {
        67: "open",
        4011: "unknown",  # accepted only from some source addresses
        69: "open",
        8080: "blocked",
    }


def test_rule_set_without_root_is_unknown_and_without_nft_open(tmp_path):
    with_nft = {("nft", "--version"): "nftables v1.1.3\n"}
    assert set(states(check(with_nft, tmp_path)).values()) == {"unknown"}
    assert set(states(check({}, tmp_path)).values()) == {"open"}


# firewalld

ZONE = """\
public (active)
  target: {target}
  icmp-block-inversion: no
  interfaces: eth0
  sources:
  services: dhcpv6-client ssh tftp
  ports: 4011/udp 8000-8100/tcp
  protocols:
  forward: yes
  masquerade: no
  rich rules:
{rich}"""

TFTP = """\
tftp
  ports: 69/udp
  protocols:
  helpers: tftp
"""


def firewalld(target="default", rich=""):
    return {
        ("systemctl", "is-active", "firewalld"): "active\n",
        ("firewall-cmd", "--get-zone-of-interface=eth0"): "public\n",
        ("firewall-cmd", "--zone=public", "--list-all"): ZONE.format(
            target=target, rich=rich
        ),
        (
            "firewall-cmd",
            "--info-service=dhcpv6-client",
        ): "dhcpv6-client\n  ports: 546/udp\n",
        ("firewall-cmd", "--info-service=ssh"): "ssh\n  ports: 22/tcp\n",
        ("firewall-cmd", "--info-service=tftp"): TFTP,
        # firewalld's own table is judged through firewall-cmd, not here.
        NFT: '{"nftables": [{"chain": {"family": "inet", "table": "firewalld", '
        '"name": "filter_INPUT", "type": "filter", "hook": "input", "prio": 10, '
        '"policy": "accept"}}, {"rule": {"family": "inet", "table": "firewalld", '
        '"chain": "filter_INPUT", "expr": [{"drop": null}]}}]}',
    }


def test_firewalld_zone_ports_and_services(tmp_path):
    findings = check(firewalld(), tmp_path)
    assert states(findings) == {67: "blocked", 4011: "open", 69: "open", 8080: "open"}
    assert findings[0].reason == "not allowed in firewalld zone public"


def test_firewalld_zone_that_accepts_everything(tmp_path):
    assert set(states(check(firewalld(target="ACCEPT"), tmp_path)).values()) == {"open"}


def test_firewalld_rich_rules_make_the_rest_unknown(tmp_path):
    rich = '\trule family="ipv4" source address="10.0.0.0/8" accept\n'
    assert states(check(firewalld(rich=rich), tmp_path))[67] == "unknown"


def test_firewalld_is_asked_only_as_root(tmp_path):
    # Without root, firewalld would ask for a password in a desktop dialog
    # (polkit) for reading a zone's settings; only sudo -n is ever tried.
    calls = []
    findings = check(firewalld(), tmp_path, root=False, calls=calls)
    assert set(states(findings).values()) == {"unknown"}
    assert firewall.ROOT_ONLY in findings[0].reason
    asked = [as_root for command, as_root in calls if command[0] == "firewall-cmd"]
    assert asked and all(asked)


# ufw

UFW = """\
Status: active
Logging: on (low)
Default: {default} (incoming), allow (outgoing), disabled (routed)
New profiles: skip

To                         Action      From
--                         ------      ----
22/tcp                     ALLOW IN    Anywhere
69/udp on eth1             ALLOW IN    Anywhere
67,4011/udp on eth0        ALLOW IN    Anywhere
8000:9000/tcp              DENY IN     Anywhere
OpenSSH                    ALLOW IN    Anywhere
22/tcp (v6)                ALLOW IN    Anywhere (v6)
"""


def ufw(default="deny"):
    return {("ufw", "status", "verbose"): UFW.format(default=default), NFT: "{}"}


def test_ufw_rules_in_order_then_the_default(tmp_path):
    findings = check(ufw(), tmp_path, "ENABLED=yes\n")
    assert states(findings) == {
        67: "open",
        4011: "open",
        69: "blocked",
        8080: "blocked",
    }
    assert findings[3].reason.startswith("ufw rule '8000:9000/tcp")


def test_ufw_default_allow_and_ufw_without_root(tmp_path):
    allow = check(ufw(default="allow"), tmp_path, "ENABLED=yes\n")
    assert states(allow)[69] == "open"
    assert states(allow)[8080] == "blocked"
    no_root = check({NFT: "{}"}, tmp_path, "ENABLED=yes\n")
    assert set(states(no_root).values()) == {"unknown"}
