"""primer command line."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from pathlib import Path

from . import (
    Error,
    __version__,
    assets,
    config,
    firewall,
    initconf,
    paths,
    provision,
    server,
)
from .state import State, local_time


def default_config() -> Path:
    """Return the configuration path: $PRIMER_CONFIG or the XDG default."""
    return Path(os.environ.get("PRIMER_CONFIG") or paths.default_config())


def cmd_init(path: Path) -> int:
    """Write a configuration pre-filled from this host, never over an existing file."""
    host = initconf.detect()
    paths.make_dirs(path.parent)
    try:
        with path.open("x", encoding="utf-8") as f:
            f.write(initconf.render(host))
    except FileExistsError:
        print(f"primer: {path} already exists; not overwriting it", file=sys.stderr)
        return 1
    check = "primer check" if path == default_config() else f"primer -c {path} check"
    print(f"Created {path.resolve()} from the settings of this host:")
    print("\n".join(initconf.summary(host)))
    print(
        "Where several values were found, the first is active and the others are\n"
        "commented out below it. Add the machines to install as [machines.NAME]\n"
        "tables (an example is at the end of the file), then validate the file\n"
        f"with: {check}"
    )
    return 0


def cmd_check(cfg: config.Config, args) -> int:
    """Report the configuration as valid, missing assets and firewall ports."""
    print(
        f"{cfg.path}: OK ({len(cfg.machines)} machines, {len(cfg.profiles)} profiles)"
    )
    missing = assets.missing(cfg)
    for path in missing:
        print(f"missing asset: {path}")
    if missing:
        print("Run `primer fetch-assets` to download the missing assets.")
    findings = firewall.check(cfg.server.interface, cfg.server.http_port)
    print(
        f"firewall on {cfg.server.interface} (the ports need to be open only "
        "while `primer serve` runs):"
    )
    width = max(len(str(f.port)) for f in findings)
    for f in findings:
        state = f.state.upper() if f.state == firewall.BLOCKED else f.state
        print(f"  {str(f.port).ljust(width)}  {state.ljust(7)}  {f.reason}")
    if any(f.state == firewall.BLOCKED for f in findings):
        print(
            "Open the blocked ports before `primer serve` (see Firewall in the README)."
        )
    if any(firewall.ROOT_ONLY in f.reason for f in findings):
        print(
            "`primer serve` reads the rules that can be read only as root, after "
            "sudo has started dnsmasq."
        )
    return 1 if missing else 0


def cmd_status(cfg: config.Config, args) -> int:
    """Print a table of machines with their authorization and last event."""
    state = State(cfg.server.state_dir)
    arms = state.all_arms()
    done = state.all_provisioned()
    last_event = {e.get("machine"): e for e in state.events()}
    rows = [
        ("MACHINE", "UUID", "PROFILE", "AUTHORIZATION", "PROVISIONED", "LAST EVENT")
    ]
    for name, machine in cfg.machines.items():
        arm = arms.get(name)
        if arm is None:
            auth = "-"
        elif provision.expired(arm) and arm["phase"] != "installing":
            auth = "expired"
        else:
            auth = f"{arm['phase']} until {local_time(arm['expires_at'], '%H:%M')}"
        event = last_event.get(name)
        rows.append(
            (
                name,
                machine.uuid,
                machine.profile,
                auth,
                local_time(done[name]["completed_at"]) if name in done else "-",
                f"{event['event']} {local_time(event['time'])}" if event else "-",
            )
        )
    for name in sorted(set(arms) - set(cfg.machines)):
        rows.append(
            (name, "?", "?", f"{arms[name]['phase']} (not in config)", "-", "-")
        )
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for r in rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip())
    return 0


def cmd_arm(cfg: config.Config, args) -> int:
    """Authorize a machine to be installed on its next network boot."""
    machine = cfg.machine(args.machine)
    ttl = args.ttl or cfg.server.arm_ttl_minutes
    record = provision.arm(
        cfg, State(cfg.server.state_dir), machine.name, ttl, args.reinstall
    )
    disk = machine.disk if machine.disk != "auto" else "its only internal disk"
    print(f"ARMED {machine.name} (uuid {machine.uuid}).")
    print(
        f"Its next network boot until {local_time(record['expires_at'])} will ERASE {disk}"
    )
    print(
        f"and install profile {machine.profile!r}. "
        f"Revoke the authorization with: primer disarm {machine.name}"
    )
    return 0


def cmd_disarm(cfg: config.Config, args) -> int:
    """Withdraw the authorization of one machine or of all machines."""
    state = State(cfg.server.state_dir)
    if args.all == bool(args.machine):
        print("primer: either a machine name or --all is required", file=sys.stderr)
        return 2
    names = list(state.all_arms()) if args.all else [args.machine]
    if not names:
        print("nothing is armed")
    for name in names:
        print(
            f"{name}: {'disarmed' if provision.disarm(state, name) else 'was not armed'}"
        )
    return 0


def cmd_serve(cfg: config.Config, args) -> int:
    """Run the provisioning server."""
    return server.serve(cfg)


def cmd_fetch_assets(cfg: config.Config, args) -> int:
    """Download the boot assets."""
    assets.fetch(cfg, args.force, args.arch_source)
    return 0


def _inventory_groups(cfg: config.Config) -> dict[str, dict[str, dict[str, str]]]:
    """Return the provisioned machines' Ansible host variables by group (profile)."""
    groups: dict[str, dict[str, dict[str, str]]] = {}
    for name, record in State(cfg.server.state_dir).all_provisioned().items():
        machine = cfg.machines.get(name)
        if machine is None:
            continue
        groups.setdefault(machine.profile.replace("-", "_"), {})[name] = {
            "ansible_host": record.get("address") or machine.hostname,
            "ansible_user": "root",
        }
    return dict(sorted(groups.items()))


def _yaml_scalar(value: str) -> str:
    """Return VALUE as a YAML string: plain if YAML reads it back as that string."""
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]*", value) and value.lower() not in {
        "y", "n", "yes", "no", "true", "false", "on", "off", "null",
    }:  # fmt: skip
        return value
    return json.dumps(value)  # a JSON string is a double-quoted YAML string


def cmd_inventory(cfg: config.Config, args) -> int:
    """Print the Ansible inventory of provisioned machines, grouped by profile."""
    groups = _inventory_groups(cfg)
    if args.format == "ini":
        for group, hosts in groups.items():
            print(f"[{group}]")
            for name, variables in hosts.items():
                print(name, *(f"{k}={v}" for k, v in variables.items()))
            print()
        return 0
    if not groups:
        print("all: {}")
        return 0
    print("all:\n  children:")
    for group, hosts in groups.items():
        print(f"    {_yaml_scalar(group)}:\n      hosts:")
        for name, variables in hosts.items():
            print(f"        {_yaml_scalar(name)}:")
            for key, value in variables.items():
                print(f"          {key}: {_yaml_scalar(value)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse the command line and run the command; return the exit status."""
    parser = argparse.ArgumentParser(
        prog="primer",
        description="Install operating systems on UEFI machines over the network.",
    )
    parser.add_argument("--version", action="version", version=f"primer {__version__}")
    parser.add_argument(
        "-c",
        "--config",
        type=Path,
        default=default_config(),
        help=(
            "configuration file (default: $PRIMER_CONFIG or "
            f"{paths.show(paths.default_config())})"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the configuration file from this host")
    sub.add_parser(
        "check", help="validate the configuration and boot assets"
    ).set_defaults(func=cmd_check)
    sub.add_parser(
        "status", help="show machines, authorizations and results"
    ).set_defaults(func=cmd_status)

    p = sub.add_parser(
        "arm", help="authorize ONE destructive installation of a machine"
    )
    p.add_argument("machine")
    p.add_argument(
        "--ttl",
        type=int,
        metavar="MINUTES",
        help="authorization lifetime (default from config)",
    )
    p.add_argument(
        "--reinstall",
        action="store_true",
        help="allow arming an already provisioned machine",
    )
    p.set_defaults(func=cmd_arm)

    p = sub.add_parser("disarm", help="revoke an authorization")
    p.add_argument("machine", nargs="?")
    p.add_argument("--all", action="store_true")
    p.set_defaults(func=cmd_disarm)

    p = sub.add_parser(
        "serve",
        help="run ProxyDHCP/TFTP/HTTP in the foreground until Ctrl-C "
        "(asks for sudo to start dnsmasq)",
    )
    p.add_argument(
        "-v", "--verbose", action="store_true", help="log DHCP and HTTP details"
    )
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("fetch-assets", help="download iPXE and the installation images")
    p.add_argument(
        "--force", action="store_true", help="download again even if present"
    )
    p.add_argument(
        "--arch-source",
        metavar="URL",
        help="Arch ISO directory (default: geo mirror, latest)",
    )
    p.set_defaults(func=cmd_fetch_assets)

    p = sub.add_parser(
        "inventory", help="print an Ansible inventory of provisioned machines"
    )
    p.add_argument(
        "-f",
        "--format",
        choices=["yaml", "ini"],
        default="yaml",
        help="inventory file format (default: yaml)",
    )
    p.set_defaults(func=cmd_inventory)

    args = parser.parse_args(argv)
    if os.geteuid() == 0 and (
        os.environ.get("SUDO_USER") or os.environ.get("DOAS_USER")
    ):
        # It would use root's configuration and leave root-owned files behind.
        print(
            "primer: run primer as a regular user, not through sudo; `primer serve`\n"
            "uses sudo only to start dnsmasq",
            file=sys.stderr,
        )
        return 2
    logging.basicConfig(
        level=logging.DEBUG if getattr(args, "verbose", False) else logging.INFO,
        format="%(asctime)s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    try:
        if args.command == "init":
            return cmd_init(args.config)
        return args.func(config.load(args.config), args)
    except (Error, OSError) as e:
        print(f"primer: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
