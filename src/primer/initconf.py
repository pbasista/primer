"""Initial configuration for `primer init`, pre-filled from the serving host.

Every setting is detected from the host primer runs on. Where the host offers
several candidates (interfaces, addresses, SSH keys, ...), all of them are
written: the first one active, the others commented out below it, so choosing
another is a matter of moving a `#`. Detection never fails; whatever cannot be
found falls back to a default or is left for the user to fill in.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import paths
from .distros import common


@dataclass(frozen=True)
class Choice:
    """A detected value and where it was found."""

    value: str
    note: str  # where the value was found


@dataclass(frozen=True)
class Interface:
    """A network interface with its IPv4 addresses."""

    name: str
    addresses: tuple[str, ...]  # "192.0.2.10/24", primary first
    default_route: bool


@dataclass(frozen=True)
class Host:
    """Settings detected on this host to pre-fill a configuration."""

    interfaces: list[Interface]
    timezones: list[Choice]
    locales: list[Choice]
    keymaps: list[Choice]
    ssh_keys: list[Choice]
    mirrors: list[Choice]
    user: str | None  # login name of the user running primer


def detect() -> Host:
    """Collect the settings of this host and of the user running primer."""
    root, home = Path("/"), Path.home()
    return Host(
        interfaces=interfaces(_ip("addr"), _ip("route", "show", "default")),
        timezones=timezones(root, os.environ),
        locales=locales(root, os.environ),
        keymaps=keymaps(root),
        ssh_keys=ssh_keys(home, _ssh_agent_keys()),
        mirrors=mirrors(root),
        user=user_name(),
    )


# Detection. Each function returns candidates in order of preference, without
# duplicates, and only values the configuration validation accepts.


def _ip(*args: str) -> str:
    try:
        return subprocess.run(
            ["ip", "-j", "-4", *args],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,  # no output on failure is "nothing detected"
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def interfaces(addr_json: str, route_json: str) -> list[Interface]:
    """Interfaces that are not down and have a global IPv4 address.

    Interfaces carrying a default route come first (lowest metric first): that
    is almost always the LAN the machines to install are on.
    """
    try:
        links = json.loads(addr_json or "[]")
        routes = json.loads(route_json or "[]")
    except json.JSONDecodeError:
        return []
    routes = sorted(routes, key=lambda r: r.get("metric", 0))
    with_default = list(dict.fromkeys(r["dev"] for r in routes if "dev" in r))
    found = []
    for link in links:
        if link.get("operstate") == "DOWN" or "LOOPBACK" in link.get("flags", []):
            continue
        addresses = tuple(
            f"{a['local']}/{a['prefixlen']}"
            for a in link.get("addr_info", [])
            if a.get("family") == "inet" and a.get("scope") == "global"
        )
        if addresses:
            name = link["ifname"]
            found.append(Interface(name, addresses, name in with_default))
    order = {name: i for i, name in enumerate(with_default)}
    return sorted(found, key=lambda i: order.get(i.name, len(order)))


def _unique(choices: list[Choice], pattern: re.Pattern[str]) -> list[Choice]:
    seen: set[str] = set()
    result = []
    for c in choices:
        if pattern.match(c.value) and c.value not in seen:
            seen.add(c.value)
            result.append(c)
    return result


def _assignments(path: Path) -> dict[str, str]:
    """KEY=value lines of a shell-style file such as /etc/locale.conf."""
    try:
        text = path.read_text()
    except (OSError, UnicodeDecodeError):
        return {}
    result = {}
    for line in text.splitlines():
        m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line)
        if m:
            result[m[1]] = m[2].strip().strip("\"'")
    return result


def timezones(root: Path, env: os._Environ[str] | dict[str, str]) -> list[Choice]:
    """Return the time zones configured on the host, most relevant first."""
    found = []
    try:
        target = os.readlink(root / "etc/localtime")
    except OSError:
        target = ""
    if "zoneinfo/" in target:
        zone = target.split("zoneinfo/", 1)[1].removeprefix("posix/")
        found.append(Choice(zone.removeprefix("right/"), "/etc/localtime"))
    try:
        found.append(
            Choice((root / "etc/timezone").read_text().strip(), "/etc/timezone")
        )
    except (OSError, UnicodeDecodeError):
        pass
    found.append(Choice(env.get("TZ", "").removeprefix(":"), "$TZ"))
    return _unique(found, common.TIMEZONE_RE)


def _normalize_locale(value: str) -> str:
    # locale.gen spells the charset "UTF-8"; environments often say "utf8".
    return re.sub(r"\.utf-?8$", ".UTF-8", value, flags=re.IGNORECASE)


def locales(root: Path, env: os._Environ[str] | dict[str, str]) -> list[Choice]:
    """Return the locales configured on the host, most relevant first."""
    found = []
    for name in ("etc/locale.conf", "etc/default/locale"):
        values = _assignments(root / name)
        for key in ["LANG", *sorted(k for k in values if k.startswith("LC_"))]:
            if key in values:
                found.append(
                    Choice(_normalize_locale(values[key]), f"{key} in /{name}")
                )
    for key in ("LC_ALL", "LANG"):
        found.append(Choice(_normalize_locale(env.get(key, "")), f"${key}"))
    return _unique(found, common.LOCALE_RE)


# X11 layout names whose console keymap is called differently.
XKB_TO_KEYMAP = {"gb": "uk"}


def keymaps(root: Path) -> list[Choice]:
    """Return the keymaps configured on the host, most relevant first."""
    vconsole = _assignments(root / "etc/vconsole.conf")
    found = [Choice(vconsole.get("KEYMAP", ""), "KEYMAP in /etc/vconsole.conf")]
    for name, values in (
        ("etc/vconsole.conf", vconsole),
        ("etc/default/keyboard", _assignments(root / "etc/default/keyboard")),
    ):
        for layout in values.get("XKBLAYOUT", "").split(","):
            layout = layout.strip()
            note = f"X11 layout in /{name}"
            found.append(Choice(XKB_TO_KEYMAP.get(layout, layout), note))
    return _unique(found, common.KEYMAP_RE)


def _ssh_agent_keys() -> str:
    if not os.environ.get("SSH_AUTH_SOCK"):
        return ""
    try:
        return subprocess.run(
            ["ssh-add", "-L"], capture_output=True, text=True, timeout=5, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


KEY_IN_LINE_RE = re.compile(
    r"(?:^|\s)((?:ssh-|ecdsa-|sk-)\S+ [A-Za-z0-9+/=]+(?: .*)?)$"
)
PREFERRED_KEY_FILES = [
    "id_ed25519.pub",
    "id_ed25519_sk.pub",
    "id_ecdsa.pub",
    "id_ecdsa_sk.pub",
    "id_rsa.pub",
]


def ssh_keys(home: Path, agent_output: str) -> list[Choice]:
    """Public keys of the current user: key files, the agent, authorized_keys."""
    ssh = home / ".ssh"
    try:
        files = sorted(
            (p for p in ssh.glob("*.pub") if not p.name.endswith("-cert.pub")),
            key=lambda p: (
                PREFERRED_KEY_FILES.index(p.name)
                if p.name in PREFERRED_KEY_FILES
                else len(PREFERRED_KEY_FILES),
                p.name,
            ),
        )
    except OSError:
        files = []

    def read(path: Path, note: str) -> list[tuple[str, str]]:
        try:
            return [(line, note) for line in path.read_text().splitlines()]
        except (OSError, UnicodeDecodeError):
            return []

    # Agent keys (hardware tokens, password managers) come after the key files
    # and before the keys that may already log in to this host.
    lines = [line for p in files for line in read(p, f"~/.ssh/{p.name}")]
    lines += [(line, "ssh-agent") for line in agent_output.splitlines()]
    lines += read(ssh / "authorized_keys", "~/.ssh/authorized_keys")
    seen: set[str] = set()
    result = []
    for line, note in lines:
        m = KEY_IN_LINE_RE.search(line.strip())
        if not m or not common.SSH_KEY_RE.match(m[1]) or "-cert-" in m[1].split()[0]:
            continue
        blob = m[1].split()[1]
        if blob not in seen:
            seen.add(blob)
            result.append(Choice(m[1], note))
    return result


def mirrors(root: Path) -> list[Choice]:
    """Active Arch Linux x86_64 mirrors of the host's pacman mirrorlist.

    Only URLs in the official `$repo/os/$arch` layout are taken: Arch Linux
    ARM and other derivatives use a different layout and packages that do not
    fit the x86_64 machines primer installs.
    """
    try:
        text = (root / "etc/pacman.d/mirrorlist").read_text()
    except (OSError, UnicodeDecodeError):
        return []
    found = [
        Choice(m[1], "/etc/pacman.d/mirrorlist")
        for m in re.finditer(r"(?m)^\s*Server\s*=\s*(\S+)", text)
        if "/$repo/os/$arch" in m[1]
    ]
    return _unique(found, common.MIRROR_RE)


def user_name() -> str | None:
    """Return the login name of the user running primer, if valid for the system."""
    try:
        name = getpass.getuser()
    except OSError:
        return None
    return name if common.USER_RE.match(name) and name != "root" else None


# Rendering


def _toml(value: str) -> str:
    # JSON string escapes are a subset of TOML basic-string escapes.
    return json.dumps(value, ensure_ascii=False)


def _aligned(rows: list[tuple[str, str]]) -> list[str]:
    """Code/comment pairs with the comments in one column."""
    width = max((len(code) for code, note in rows if note), default=0)
    return [f"{code.ljust(width)}  # {note}" if note else code for code, note in rows]


def _default(key: str) -> str:
    return common.SETTINGS[key][1]


def _locale_settings(host: Host) -> list[tuple[str, list[Choice]]]:
    return [
        ("timezone", host.timezones),
        ("locale", host.locales),
        ("keymap", host.keymaps),
    ]


def _choices(key: str, choices: list[Choice]) -> list[tuple[str, str]]:
    """Rows for KEY: the first choice active unless it is the default.

    A key left at its default stays commented out, and every row's comment
    names the default, so that it is clear also after choosing another value.
    """
    default = _default(key)
    note = f"default: {_toml(default)}"
    if not choices:
        return [(f"# {key} = {_toml(default)}", f"{note}; not detected on this host")]
    rows = []
    for i, c in enumerate(choices):
        active = i == 0 and c.value != default
        rows.append(
            (f"{'' if active else '# '}{key} = {_toml(c.value)}", f"{c.note}; {note}")
        )
    return rows


def _interface_rows(found: list[Interface]) -> list[tuple[str, str]]:
    if not found:
        return [
            ('# interface = "eth0"', "no IPv4 interface detected; set it here"),
        ]
    rows: list[tuple[str, str]] = []
    for i, iface in enumerate(found):
        off = "" if i == 0 else "# "
        details = (["default route"] if iface.default_route else []) + (
            [iface.addresses[0]] if len(iface.addresses) == 1 else []
        )
        if i and len(found[i - 1].addresses) > 1:
            rows.append(("#", ""))
        rows.append((f"{off}interface = {_toml(iface.name)}", ", ".join(details)))
        if len(iface.addresses) > 1:
            for j, address in enumerate(iface.addresses):
                code = f"address = {_toml(address.split('/')[0])}"
                rows.append((f"{off}{'' if j == 0 else '# '}{code}", address))
    return rows


def render(host: Host) -> str:
    """Return the configuration file text for HOST."""
    # Keys are too long and too different in length to share a comment column.
    keys = [
        f"    {'' if i == 0 else '# '}{_toml(c.value)},  # {c.note}"
        for i, c in enumerate(host.ssh_keys)
    ]
    if host.mirrors:
        mirror = [
            (
                f"{'' if i == 0 else '# '}mirror = {_toml(c.value)}",
                f"{c.note}; default: the live image's mirrorlist",
            )
            for i, c in enumerate(host.mirrors)
        ]
    else:
        mirror = [
            (
                '# mirror = "http://pkgcache.example.invalid:9129/repo/archlinux/$repo/os/$arch"',
                "default: the live image's mirrorlist",
            )
        ]
    lines = [
        "# primer configuration, created by `primer init` from the settings of this",
        "# host. Where several values were found, the first is active and the others",
        "# are commented out below it; move the `#` to select another one. A setting",
        "# at its default stays commented out; every comment names the default.",
        "# Validate this file with `primer check`. Nothing here is secret: installer",
        "# scripts are served over unencrypted HTTP.",
        "",
        "[server]",
        "# LAN interface for ProxyDHCP, TFTP and HTTP. `address` is only needed when",
        "# the interface has several IPv4 addresses; each interface has its own",
        "# `address` lines.",
        *_aligned(_interface_rows(host.interfaces)),
        *_aligned(
            [
                ("# http_port = 8080", "default: 8080"),
                (
                    "# arm_ttl_minutes = 60",
                    "default: 60; validity of an authorization by `primer arm`",
                ),
            ]
        ),
        "# Locations of the authorization state and the downloaded boot files.",
        "# Relative paths are relative to this file.",
        *_aligned(
            [
                (
                    f"# state_dir = {_toml(paths.show(paths.default_state_dir()))}",
                    f"default: {_toml(paths.show(paths.default_state_dir()))}",
                ),
                (
                    f"# assets_dir = {_toml(paths.show(paths.default_assets_dir()))}",
                    f"default: {_toml(paths.show(paths.default_assets_dir()))}; "
                    "~1 GB after `primer fetch-assets`",
                ),
            ]
        ),
        "",
        "# Installation settings, used by machines. `distro` is one of arch, debian,",
        "# fedora and nixos; the README lists the keys of each.",
        "[profiles.arch-server]",
        'distro = "arch"',
        '# filesystem = "btrfs"  # default: "btrfs"; root file system: btrfs, ext4 or xfs',
        *_aligned(
            [
                row
                for key, found in _locale_settings(host)
                for row in _choices(key, found)
            ]
        ),
        'packages = ["python", "sudo"]  # additional packages (Ansible requires python); default: none',
        "# Root has no password: SSH with these keys is the only way to log in.",
        "ssh_authorized_keys = [",
        *(
            keys
            or [
                "    # no public key found in ~/.ssh or ssh-agent; add at least one here"
            ]
        ),
        "]",
        *_aligned(mirror),
        "# Optional regular account. It has no password either and logs in with",
        "# its own SSH keys; user_sudo = true allows it sudo without a password.",
        f"# user = {_toml(host.user or 'admin')}  # default: no regular account"
        + ("; login name of the user running `primer init`" if host.user else ""),
        "# user_ssh_authorized_keys = [",
        *(f"#     {_toml(c.value)},  # {c.note}" for c in host.ssh_keys[:1]),
        "# ]",
        "# user_sudo = true  # default: false",
        "",
        "# One table per machine to install. To find a machine's UUID and MAC",
        "# address, boot it from the network while `primer serve` runs: both are",
        "# logged. On a running Linux, the UUID is in /sys/class/dmi/id/product_uuid.",
        "#",
        "# [machines.web1]",
        '# uuid = "11111111-2222-4333-8444-555555555555"',
        '# mac = ["02:00:00:00:00:01"]  # optional; recommended',
        '# hostname = "web1"            # default: the machine name',
        '# profile = "arch-server"',
        '# disk = "auto"                # or /dev/disk/by-id/...; "auto" = the only internal disk',
    ]
    return "\n".join(lines) + "\n"


def summary(host: Host) -> list[str]:
    """One line per setting: what is active and how many alternatives exist."""

    def line(name: str, active: str | None, total: int, missing: str) -> str:
        if active is None:
            return f"  {name:<20} {missing}"
        more = f"  (+{total - 1} commented out)" if total > 1 else ""
        return f"  {name:<20} {active}{more}"

    first = host.interfaces[0] if host.interfaces else None
    key = host.ssh_keys[0] if host.ssh_keys else None
    return [
        line(
            "interface",
            f"{first.name} ({first.addresses[0]})" if first else None,
            len(host.interfaces),
            "NONE FOUND: set it in the file; `primer check` fails until then",
        ),
        *(
            line(
                name,
                c[0].value if c else None,
                len(c),
                f"not found, using {_default(name)}",
            )
            for name, c in _locale_settings(host)
        ),
        line(
            "ssh_authorized_keys",
            f"{key.value.split()[0]} … ({key.note})" if key else None,
            len(host.ssh_keys),
            "NONE FOUND: add one to the file; `primer check` fails until then",
        ),
        line(
            "mirror",
            host.mirrors[0].value if host.mirrors else None,
            len(host.mirrors),
            "none, using the live image's mirrorlist",
        ),
    ]
