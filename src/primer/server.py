"""primer's HTTP server and the `serve` process supervisor.

Endpoints:

    GET  /boot.ipxe              iPXE script every client runs: report its identity
    GET  /ipxe?uuid=&mac=        decision: boot the installer or exit (next boot option)
    GET  /install/<token>        installer shell script for the live environment
    POST /api/<token>/<action>   installer callbacks: verify, progress, complete, failed
    GET  /assets/<distro>/<file> boot files (allow-listed per distro)
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import shlex
import signal
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from . import Error, assets, config, firewall, provision
from .config import Config, ConfigError, Machine
from .distros import live
from .dnsmasq import Dnsmasq
from .progress import BootWatch
from .state import State, local_time

log = logging.getLogger("primer")

INSTALLER_LIBS = [
    Path(__file__).with_name("installer") / name for name in ("common.sh", "system.sh")
]
MAX_BODY = 64 * 1024
PARTIAL_CONTENT = 206


# iPXE scripts. Every path that does not boot an installer (refusal,
# unreachable server, failed download) ends in `exit 1`, and the firmware
# moves on to its next boot option, usually the local disk.


def ipxe_identify(base_url: str) -> str:
    """Return the iPXE script that reports the client identity to primer."""
    return f"""#!ipxe
echo primer: identifying ${{uuid}} (${{netX/mac}})
chain {base_url}/ipxe?uuid=${{uuid}}&mac=${{netX/mac:hexhyp}}&serial=${{serial:uristring}} || goto done
:done
echo primer: no network installation - continuing with the next boot option
sleep 3
exit 1
"""


def ipxe_refuse(reason: str) -> str:
    """Return an iPXE script that prints REASON and exits."""
    # Only harmless characters: iPXE would expand ${...} in the reason.
    text = re.sub(r"[^A-Za-z0-9 .,:=/_@()+-]", "?", reason.replace("'", ""))[:300]
    return f"#!ipxe\necho primer: {text}\nsleep 2\nexit 1\n"


def ipxe_boot_installer(
    base_url: str, cfg: Config, machine: Machine, token: str
) -> str:
    """Return the iPXE script that boots the live system to install MACHINE."""
    profile = cfg.profiles[machine.profile]
    boot = live.ipxe_boot(
        f"{base_url}/assets/{live.DIRECTORY}/", f"{base_url}/install/{token}"
    )
    return (
        f"#!ipxe\necho primer: {machine.name} is authorized - "
        f"booting the {profile.distro} installer\n{boot}\n"
    )


def installer_script(base_url: str, cfg: Config, machine: Machine, token: str) -> str:
    """Return the bash script the live system runs: variables, libraries, distro."""
    profile = cfg.profiles[machine.profile]
    distro = profile.distro_module
    variables = {
        "PRIMER_URL": base_url,
        "PRIMER_TOKEN": token,
        "PRIMER_MACHINE": machine.name,
        "PRIMER_UUID": machine.uuid,
        "PRIMER_DISK": machine.disk,
        "PRIMER_ASSETS": f"{base_url}/assets/{profile.distro}/",
        **distro.installer_vars(machine, profile.settings),
    }
    return "\n".join(
        [
            "#!/usr/bin/env bash",
            f"# primer installer for {machine.name} (profile {profile.name}, distro {profile.distro})",
            *(_bash_assign(k, v) for k, v in variables.items()),
            "",
            *(lib.read_text() for lib in INSTALLER_LIBS),
            distro.INSTALLER.read_text(),
            "primer_main",
            "",
        ]
    )


def _bash_assign(name: str, value) -> str:
    if isinstance(value, (list, tuple)):
        return f"{name}=({' '.join(shlex.quote(str(v)) for v in value)})"
    return f"{name}={shlex.quote(str(value))}"


class ProvisioningServer(ThreadingHTTPServer):
    """The HTTP server with the state and settings its handlers use."""

    daemon_threads = True

    def __init__(
        self,
        address,
        config_path: Path,
        state: State,
        base_url: str,
        assets_dir: Path,
        watch: BootWatch | None = None,
    ):
        """Serve on ADDRESS with the given configuration, state and assets."""
        super().__init__(address, Handler)
        self.config_path = config_path
        self.state = state
        self.base_url = base_url
        self.assets_dir = assets_dir
        self.watch = watch

    def load_config(self) -> Config:
        """Read the configuration file again."""
        # Re-read on every request so `primer arm` after an edit sees the
        # same configuration as the server. A broken file refuses everything.
        return config.load(self.config_path)


class Handler(BaseHTTPRequestHandler):
    """The handler of the provisioning HTTP endpoints."""

    server: ProvisioningServer
    protocol_version = "HTTP/1.1"
    server_version = "primer"

    def log_message(self, format: str, *args: object) -> None:
        """Log requests at debug level."""
        log.debug("%s %s", self.client_address[0], format % args)

    def _reply(self, status: int, body: str) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_GET(self) -> None:
        """Serve iPXE scripts, installer scripts and assets."""
        url = urlsplit(self.path)
        if url.path == "/boot.ipxe":
            if self.server.watch is not None:
                self.server.watch.boot_script(self.client_address[0])
            return self._reply(200, ipxe_identify(self.server.base_url))
        if url.path == "/ipxe":
            return self._reply(200, self._decide(dict(parse_qsl(url.query))))
        if m := re.fullmatch(r"/install/([A-Za-z0-9_-]+)", url.path):
            return self._installer(m[1])
        m = re.fullmatch(r"/assets/([a-z0-9]+)/(.+)", url.path)
        if m and assets.served(m[1], m[2]):
            return self._send_file(self.server.assets_dir / m[1] / m[2])
        return self._reply(404, "not found\n")

    do_HEAD = do_GET

    def _decide(self, query: dict[str, str]) -> str:
        client = self.client_address[0]
        uuid, mac = query.get("uuid", ""), query.get("mac", "")
        try:
            cfg = self.server.load_config()
            machine, token = provision.authorize_boot(
                cfg, self.server.state, uuid, mac, client
            )
        except ConfigError as e:
            log.error("configuration error, refusing all installs: %s", e)
            return ipxe_refuse("server configuration error")
        except Error as e:
            log.info(
                "boot from %s (uuid=%r mac=%r serial=%r): %s",
                client,
                uuid,
                mac,
                query.get("serial", ""),
                e,
            )
            return ipxe_refuse(str(e))
        return ipxe_boot_installer(self.server.base_url, cfg, machine, token)

    def _installer(self, token: str) -> None:
        client = self.client_address[0]
        try:
            cfg = self.server.load_config()
            machine = provision.session(cfg, self.server.state, token)
        except Error as e:
            log.warning("installer download refused for %s: %s", client, e)
            return self._reply(403, f"refused: {e}\n")
        log.info("%s (%s) is downloading its installer", machine.name, client)
        self._reply(200, installer_script(self.server.base_url, cfg, machine, token))

    def do_POST(self) -> None:
        """Handle an installer callback."""
        client = self.client_address[0]
        m = re.fullmatch(
            r"/api/([A-Za-z0-9_-]+)/(verify|progress|complete|failed)",
            urlsplit(self.path).path,
        )
        length = int(self.headers.get("Content-Length") or 0)
        if not m or length > MAX_BODY:
            # The unread body would be parsed as the next request.
            self.close_connection = True
            if not m:
                return self._reply(404, "not found\n")
            return self._reply(413, "request too large\n")
        form = dict(parse_qsl(self.rfile.read(length).decode(errors="replace")))
        token, action = m[1], m[2]
        state = self.server.state
        try:
            if action == "verify":
                machine = provision.verify(
                    self.server.load_config(),
                    state,
                    token,
                    form.get("uuid", ""),
                    form.get("macs", ""),
                    form.get("disk", ""),
                    client,
                )
                self._reply(200, f"VERIFIED {machine.name} {machine.uuid}")
            elif action == "progress":
                provision.progress(state, token, form.get("message", "")[:500])
                self._reply(200, "OK")
            elif action == "complete":
                self._reply(200, f"COMPLETE {provision.complete(state, token, client)}")
            else:
                provision.fail(state, token, form.get("reason", "")[:500], client)
                self._reply(200, "OK")
        except Error as e:
            log.warning("%s from %s refused: %s", action, client, e)
            self._reply(403, f"refused: {e}")

    def _send_file(self, path: Path) -> None:
        """Send a file; supports the single `Range` archiso uses to probe."""
        try:
            f = open(path, "rb")  # closed by `with f` below; only open() maps to 404
        except FileNotFoundError:
            return self._reply(404, "not found\n")
        with f:
            size = os.fstat(f.fileno()).st_size
            start, end, status = 0, size - 1, 200
            m = re.fullmatch(
                r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip()
            )
            if m and (m[1] or m[2]):
                if m[1]:
                    start = int(m[1])
                    end = min(int(m[2]), size - 1) if m[2] else size - 1
                else:
                    start = max(0, size - int(m[2]))
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = PARTIAL_CONTENT
            self.send_response(status)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            if status == PARTIAL_CONTENT:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command != "HEAD" and end >= start:
                self.connection.sendfile(f, start, end - start + 1)
        log.debug("sent %s to %s", path.name, self.client_address[0])


def interface_address(
    interface: str, configured: str | None
) -> ipaddress.IPv4Interface:
    """Return the IPv4 address (with prefix) primer serves on."""
    try:
        out = subprocess.run(
            ["ip", "-j", "-4", "addr", "show", "dev", interface],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as e:
        raise Error(f"cannot query interface {interface}: {e}") from None
    addrs = [
        ipaddress.IPv4Interface(f"{a['local']}/{a['prefixlen']}")
        for link in json.loads(out or "[]")
        for a in link.get("addr_info", [])
        if a.get("family") == "inet"
    ]
    if configured:
        for a in addrs:
            if str(a.ip) == configured:
                return a
        raise Error(f"address {configured} is not configured on {interface}")
    if len(addrs) != 1:
        raise Error(
            f"{interface} has {len(addrs)} IPv4 addresses; set [server] address to one of them"
        )
    return addrs[0]


def report_firewall(interface: str, http_port: int) -> None:
    """Log whether the firewall lets in the ports `primer serve` needs."""
    findings = firewall.check(interface, http_port)
    if all(f.state == firewall.OPEN for f in findings):
        reasons = "; ".join(dict.fromkeys(f.reason for f in findings))
        log.info(
            "firewall: %s are open on %s (%s)",
            ", ".join(str(f.port) for f in findings),
            interface,
            reasons,
        )
        return
    for f in findings:
        if f.state == firewall.BLOCKED:
            log.warning("firewall: %s is blocked: %s", f.port, f.reason)
        elif f.state == firewall.UNKNOWN:
            log.info("firewall: %s may be blocked: %s", f.port, f.reason)
        else:
            log.info("firewall: %s is open: %s", f.port, f.reason)
    if any(f.state == firewall.BLOCKED for f in findings):
        log.warning(
            "firewall: targets cannot boot from the network until these ports "
            "are open on %s (see Firewall in the README)",
            interface,
        )


def serve(cfg: Config) -> int:
    """Run dnsmasq and the HTTP server until Ctrl-C, SIGTERM or dnsmasq exits."""
    missing = assets.missing(cfg)
    if missing:
        raise Error(
            "missing boot assets (run `primer fetch-assets`):\n  "
            + "\n  ".join(map(str, missing))
        )
    address = interface_address(cfg.server.interface, cfg.server.address)
    base_url = f"http://{address.ip}:{cfg.server.http_port}"
    state = State(cfg.server.state_dir)
    signal.signal(signal.SIGTERM, signal.default_int_handler)

    watch = BootWatch(cfg.server.http_port)
    stop_watching = threading.Event()
    with tempfile.TemporaryDirectory(prefix="primer-") as runtime:
        dnsmasq = Dnsmasq(
            Path(runtime),
            cfg.server.interface,
            address,
            f"{base_url}/boot.ipxe",
            assets.ipxe_binary(cfg),
            watch.dnsmasq,
        )
        try:
            httpd = ProvisioningServer(
                (str(address.ip), cfg.server.http_port),
                cfg.path,
                state,
                base_url,
                cfg.server.assets_dir,
                watch,
            )
        except PermissionError:
            raise Error(
                f"cannot listen on TCP port {cfg.server.http_port}: ports below 1024 "
                "need root; set [server] http_port to 1024 or higher"
            ) from None
        http_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        try:
            dnsmasq.start()
            http_thread.start()
            threading.Thread(
                target=watch.run, args=(stop_watching,), daemon=True
            ).start()
            log.info(
                "serving on %s (%s), ProxyDHCP for %s",
                cfg.server.interface,
                base_url,
                address.network,
            )
            # After dnsmasq: sudo has just been given the password, so the
            # checks that need root can use it without asking again.
            report_firewall(cfg.server.interface, cfg.server.http_port)
            arms = state.all_arms()
            for name, arm in arms.items():
                log.warning(
                    "ARMED: %s may be ERASED on network boot (phase %s, until %s)",
                    name,
                    arm.get("phase"),
                    local_time(arm["expires_at"], "%H:%M"),
                )
            if not arms:
                log.info(
                    "no machine is armed, so nothing will be installed "
                    "(authorize one with `primer arm NAME`)"
                )
            log.info("press Ctrl-C to stop")
            status = dnsmasq.wait()
            log.error("dnsmasq exited unexpectedly (status %s); stopping", status)
            return 1
        except KeyboardInterrupt:
            log.info("stopping")
            return 0
        finally:
            stop_watching.set()
            dnsmasq.stop()
            if http_thread.is_alive():  # shutdown() waits forever otherwise
                httpd.shutdown()
            httpd.server_close()
