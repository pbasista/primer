"""Whether the serving computer's firewall lets the network-boot requests in.

The answer for each port is "open", "blocked" or "unknown". It comes from
the firewall front end in use: firewalld (`firewall-cmd`), ufw (`ufw status
verbose`) and the nftables rule set (`nft -j list ruleset`), which also holds
the rules of any other tool. All of them are read as root, through `sudo -n`,
which never asks for a password: it works as root, after `primer serve` has
started dnsmasq through sudo, or not at all, and then the answer is
"unknown". firewalld in particular must not be asked without root: on
systems with its "server" polkit policy (Fedora's default), reading a zone's
settings opens a password dialog on the desktop.

The nftables evaluation follows the input-hook chains of the ip and inet
tables for one new connection to the port, rule by rule, through jumps and
gotos. A rule it cannot judge (an address match, a verdict map, an iptables
extension) makes the answer "unknown" if it would decide the packet's fate.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

OPEN, BLOCKED, UNKNOWN = "open", "blocked", "unknown"
ROOT_ONLY = "can be read only as root"
SBIN_DIRS = ("/usr/local/sbin", "/usr/sbin", "/sbin")
UFW_CONF = Path("/etc/ufw/ufw.conf")
DHCP_PORT = 67


@dataclass(frozen=True)
class Port:
    """A port that targets connect to."""

    protocol: str  # "udp" or "tcp"
    number: int
    purpose: str

    def __str__(self) -> str:
        """Return the port as in "UDP 67 (ProxyDHCP)"."""
        return f"{self.protocol.upper()} {self.number} ({self.purpose})"


@dataclass(frozen=True)
class Finding:
    """Whether a port is open, and what says so."""

    port: Port
    state: str
    reason: str


def ports(http_port: int) -> list[Port]:
    """Return the ports `primer serve` needs open, in the order they are used."""
    return [
        Port("udp", DHCP_PORT, "ProxyDHCP"),
        Port("udp", 4011, "PXE boot server"),
        Port("udp", 69, "TFTP"),
        Port("tcp", http_port, "HTTP"),
    ]


# A command runner: (command, needs root) -> its output, or None if it failed.
Runner = Callable[[list[str], bool], "str | None"]


def run_command(command: list[str], root: bool) -> str | None:
    """Run COMMAND, through `sudo -n` if it needs root; return its output."""
    path = os.pathsep.join([os.environ.get("PATH", ""), *SBIN_DIRS])
    binary = shutil.which(command[0], path=path)
    if binary is None:
        return None
    command = [binary, *command[1:]]
    if root and os.geteuid() != 0:
        sudo = shutil.which("sudo")
        if sudo is None:
            return None
        command = [sudo, "-n", "--", *command]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def check(
    interface: str,
    http_port: int,
    run: Runner = run_command,
    ufw_conf: Path = UFW_CONF,
) -> list[Finding]:
    """Return a finding for every port `primer serve` needs."""
    wanted = ports(http_port)
    sources: list[dict[Port, tuple[str, str]]] = []
    skip_tables: set[tuple[str, str]] = set()
    # Whether firewalld runs, from systemd: firewall-cmd is never run without
    # root (see above).
    if (run(["systemctl", "is-active", "firewalld"], False) or "").strip() == "active":
        sources.append(_firewalld(interface, wanted, run))
        skip_tables |= {("inet", "firewalld"), ("ip", "firewalld")}
    if _ufw_enabled(ufw_conf):
        sources.append(_ufw(interface, wanted, run))
        skip_tables |= {("ip", "filter")}
    sources.append(_nftables(interface, wanted, run, skip_tables))
    findings = []
    for port in wanted:
        answers = [source[port] for source in sources]
        blocked = [a for a in answers if a[0] == BLOCKED]
        unknown = [a for a in answers if a[0] == UNKNOWN]
        if blocked:
            findings.append(Finding(port, BLOCKED, blocked[0][1]))
        elif unknown:
            findings.append(Finding(port, UNKNOWN, unknown[0][1]))
        else:
            findings.append(Finding(port, OPEN, "; ".join(a[1] for a in answers)))
    return findings


def _all(wanted: list[Port], state: str, reason: str) -> dict:
    return {port: (state, reason) for port in wanted}


# firewalld


def _firewalld(interface: str, wanted: list[Port], run: Runner) -> dict:
    def ask(*args: str) -> str | None:
        return run(["firewall-cmd", *args], True)

    zone = (ask(f"--get-zone-of-interface={interface}") or "").strip()
    zone = zone or (ask("--get-default-zone") or "").strip()
    listing = ask(f"--zone={zone}", "--list-all") if zone else None
    if listing is None:
        return _all(wanted, UNKNOWN, f"firewalld's settings {ROOT_ONLY}")
    zone_info = _firewalld_fields(listing)
    where = f"firewalld zone {zone}"
    if zone_info.get("target", "").upper() == "ACCEPT":
        return _all(wanted, OPEN, f"{where} accepts everything")
    allowed = zone_info.get("ports", "").split()
    allowed += [f"0-65535/{p}" for p in zone_info.get("protocols", "").split()]
    for service in zone_info.get("services", "").split():
        info = ask(f"--info-service={service}")
        if info is None:
            return _all(wanted, UNKNOWN, f"{where}: service {service} unknown")
        allowed += _firewalld_fields(info).get("ports", "").split()
    rich = zone_info.get("rich rules", "").strip()
    result = {}
    for port in wanted:
        if any(_firewalld_port_matches(spec, port) for spec in allowed):
            result[port] = (OPEN, where)
        elif rich:
            result[port] = (UNKNOWN, f"{where} has rich rules")
        else:
            result[port] = (BLOCKED, f"not allowed in {where}")
    return result


def _firewalld_fields(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    key = None
    for line in text.splitlines():
        m = re.match(r"^\s+([a-z -]+):\s?(.*)$", line)
        if m and line.startswith("  ") and not line.startswith("\t"):
            key = m[1]
            fields[key] = m[2]
        elif key == "rich rules" and line.strip():
            fields[key] += "\n" + line.strip()
    return fields


def _firewalld_port_matches(spec: str, port: Port) -> bool:
    m = re.fullmatch(r"(\d+)(?:-(\d+))?/(\w+)", spec)
    if not m or m[3] != port.protocol:
        return False
    low = int(m[1])
    return low <= port.number <= int(m[2] or low)


# ufw


def _ufw_enabled(conf: Path) -> bool:
    try:
        text = conf.read_text()
    except OSError:
        return False
    return re.search(r"(?m)^\s*ENABLED\s*=\s*yes\b", text) is not None


def _ufw(interface: str, wanted: list[Port], run: Runner) -> dict:
    status = run(["ufw", "status", "verbose"], True)
    if status is None:
        return _all(wanted, UNKNOWN, f"ufw's rules {ROOT_ONLY}")
    if "Status: active" not in status:
        return _all(wanted, OPEN, "ufw is inactive")
    default = re.search(r"Default: (\w+) \(incoming\)", status)
    result = {}
    for port in wanted:
        result[port] = _ufw_port(status, interface, port) or (
            (OPEN, "ufw allows incoming by default")
            if default and default[1] == "allow"
            else (BLOCKED, "not allowed by ufw")
        )
    return result


def _ufw_port(status: str, interface: str, port: Port) -> tuple[str, str] | None:
    rules = status.split("\n--", 1)[-1].splitlines()[1:]
    for line in rules:
        columns = re.split(r"\s{2,}", line.strip())
        if len(columns) < len(("To", "Action", "From")) or "(v6)" in line:
            continue
        to, action, source = columns[0], columns[1], columns[2]
        m = re.fullmatch(r"(Anywhere|[\d,:]+)(?:/(tcp|udp))?(?: on (\S+))?", to)
        if not m:
            continue
        numbers, protocol, on = m[1], m[2], m[3]
        if (protocol and protocol != port.protocol) or (on and on != interface):
            continue
        if numbers != "Anywhere" and not any(
            _in_range(part, port.number) for part in numbers.split(",")
        ):
            continue
        verdict = OPEN if action.startswith(("ALLOW", "LIMIT")) else BLOCKED
        if source != "Anywhere":
            return (UNKNOWN, f"ufw rule '{line.strip()}' depends on the source")
        return (verdict, f"ufw rule '{line.strip()}'")
    return None


def _in_range(part: str, number: int) -> bool:
    low, _, high = part.partition(":")
    return int(low) <= number <= int(high or low)


# nftables


def _nftables(
    interface: str, wanted: list[Port], run: Runner, skip: set[tuple[str, str]]
) -> dict:
    output = run(["nft", "-j", "list", "ruleset"], True)
    if output is None:
        if run(["nft", "--version"], False) is None:
            return _all(wanted, OPEN, "no nftables")
        return _all(wanted, UNKNOWN, f"the nftables rule set {ROOT_ONLY}")
    try:
        items = json.loads(output).get("nftables", [])
    except ValueError:
        return _all(wanted, UNKNOWN, "unreadable nftables rule set")
    ruleset = Ruleset(items, skip)
    return {port: ruleset.verdict(Packet.to(port, interface)) for port in wanted}


@dataclass(frozen=True)
class Packet:
    """The first packet of a target's request, as the input hook sees it."""

    interface: str
    protocol: str
    dport: int
    broadcast: bool

    @classmethod
    def to(cls, port: Port, interface: str) -> Packet:
        """Return the packet a target sends to PORT on INTERFACE."""
        return cls(interface, port.protocol, port.number, port.number == DHCP_PORT)


class Unknown(Exception):
    """A rule decides the packet's fate in a way the evaluation cannot tell."""


ACCEPT, DROP, RETURN = "accept", "drop", "return"
MAX_CHAIN_DEPTH = 16  # jumps followed before giving up (nft allows 16 too)
CT_NEW = {"new"}


class Ruleset:
    """The ip and inet tables of an `nft -j list ruleset`."""

    def __init__(self, items: list[dict], skip: set[tuple[str, str]]):
        """Index the chains and rules of ITEMS, without the tables in SKIP."""
        self.chains: dict[tuple[str, str, str], dict] = {}
        self.rules: dict[tuple[str, str, str], list[list[dict]]] = {}
        for item in items:
            for kind in ("chain", "rule"):
                obj = item.get(kind)
                if not obj or obj.get("family") not in ("ip", "inet"):
                    continue
                if (obj["family"], obj["table"]) in skip:
                    continue
                key = (
                    obj["family"],
                    obj["table"],
                    obj["name" if kind == "chain" else "chain"],
                )
                if kind == "chain":
                    self.chains[key] = obj
                else:
                    self.rules.setdefault(key, []).append(obj.get("expr", []))

    def verdict(self, packet: Packet) -> tuple[str, str]:
        """Return (state, reason) for PACKET over all input-hook chains."""
        base = sorted(
            (
                (c.get("prio", 0), key)
                for key, c in self.chains.items()
                if c.get("hook") == "input" and c.get("type", "filter") == "filter"
            ),
        )
        if not base:
            return OPEN, "no nftables input chain"
        for _, key in base:
            where = f"nftables chain {' '.join(key)}"
            try:
                result = self._chain(key, packet, depth=0)
            except Unknown as e:
                return UNKNOWN, f"{where}: {e}"
            if result == RETURN:
                result = self.chains[key].get("policy", ACCEPT)
            if result != ACCEPT:
                return BLOCKED, f"dropped in {where}"
        return OPEN, "accepted by nftables"

    def _chain(self, key: tuple[str, str, str], packet: Packet, depth: int) -> str:
        if depth > MAX_CHAIN_DEPTH or key not in self.chains:
            raise Unknown(f"cannot follow chain {key[2]}")
        for expr in self.rules.get(key, []):
            result = self._rule(key, expr, packet, depth)
            if result is not None:
                return result
        return RETURN

    def _rule(self, key, expr: list[dict], packet: Packet, depth: int) -> str | None:
        unsure = None
        for statement in expr:
            if "match" in statement:
                matched = _match(statement["match"], packet)
                if matched is False:
                    return None
                if matched is None:
                    unsure = f"cannot judge {json.dumps(statement['match'])}"
                continue
            verdict = self._statement(key, statement, packet, depth)
            if verdict is None:
                continue
            if unsure is not None:
                raise Unknown(unsure)
            return verdict
        return None

    def _statement(
        self, key, statement: dict, packet: Packet, depth: int
    ) -> str | None:
        name = next(iter(statement))
        if name == "accept":
            return ACCEPT
        if name in ("drop", "reject"):
            return DROP
        if name == "return":
            return RETURN
        if name in ("jump", "goto"):
            target = (key[0], key[1], statement[name]["target"])
            result = self._chain(target, packet, depth + 1)
            if name == "jump" and result == RETURN:
                return None
            return result
        if name in ("vmap", "xt", "queue"):
            raise Unknown(f"cannot judge a '{name}' statement")
        return None  # counter, log, limit, comment, set updates, ...


def _match(match: dict, packet: Packet) -> bool | None:
    """Return whether MATCH holds for PACKET; None if it cannot be told."""
    op, left, right = match.get("op", "=="), match.get("left"), match.get("right")
    value = _value(left, packet)
    if value is _NOT_APPLICABLE:
        return False
    if value is None:
        return None
    if op == "in" and isinstance(left, dict) and "ct" in left:
        op = "=="
    if op not in ("==", "!=", "in"):
        return None
    holds = _equals(value, right)
    if holds is None:
        return None
    return holds if op != "!=" else not holds


_NOT_APPLICABLE = object()


def _value(left, packet: Packet):
    if not isinstance(left, dict):
        return None
    if "meta" in left:
        key = left["meta"].get("key")
        return {
            "iifname": packet.interface,
            "iif": packet.interface,
            "l4proto": packet.protocol,
            "nfproto": "ipv4",
            "pkttype": "broadcast" if packet.broadcast else "host",
        }.get(key)
    if "payload" in left:
        payload = left["payload"]
        protocol, name = payload.get("protocol"), payload.get("field")
        if protocol in ("udp", "tcp", "th") and name == "dport":
            if protocol != "th" and protocol != packet.protocol:
                return _NOT_APPLICABLE
            return packet.dport
        if protocol == "ip" and name == "protocol":
            return packet.protocol
        return None
    if "ct" in left and left["ct"].get("key") == "state":
        return CT_NEW
    return None


def _equals(value, right) -> bool | None:
    if isinstance(value, set):  # ct state: a set of flags
        return _flags_equal(value, right)
    if isinstance(right, list):
        right = {"set": right}
    if isinstance(right, dict) and "set" in right:
        results = [_equals(value, element) for element in right["set"]]
        if any(results):
            return True
        return None if None in results else False
    if isinstance(right, dict) and "range" in right:
        low, high = right["range"]
        if isinstance(value, int) and isinstance(low, int) and isinstance(high, int):
            return low <= value <= high
        return None
    return _scalar_equal(value, right)


def _flags_equal(value: set[str], right) -> bool | None:
    names = right if isinstance(right, list) else [right]
    if isinstance(right, dict) and "set" in right:
        names = right["set"]
    if not all(isinstance(n, str) for n in names):
        return None
    return bool(value & set(names))


def _scalar_equal(value, right) -> bool | None:
    if isinstance(value, str) and isinstance(right, str):
        if right.endswith("*"):  # interface name wildcard
            return value.startswith(right[:-1])
        return value == right
    if isinstance(value, str) and isinstance(right, int):
        return {"udp": 17, "tcp": 6}.get(value) == right
    if isinstance(value, int) and isinstance(right, int):
        return value == right
    return None
