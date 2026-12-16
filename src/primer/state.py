"""Temporary provisioning state, kept apart from the human-edited configuration.

Layout (all plain files, safe to inspect with cat/jq):

    <state_dir>/arms/<machine>.json         active installation authorization
    <state_dir>/provisioned/<machine>.json  record of the last successful install
    <state_dir>/events.log                  append-only JSON-lines audit log

Both the CLI and the running server modify these files, so every change
happens under an exclusive flock on the state directory (`State.locked`).
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from . import Error, paths
from .config import NAME_RE

log = logging.getLogger("primer")


class StateError(Error):
    """An invalid or inaccessible state directory."""

    pass


def now() -> datetime:
    """Return the current time in UTC."""
    return datetime.now(UTC)


def timestamp(when: datetime | None = None) -> str:
    """Return WHEN (default: now) as an ISO 8601 timestamp."""
    return (when or now()).isoformat(timespec="seconds")


def parse_time(value: str) -> datetime:
    """Return the time of a stored timestamp."""
    return datetime.fromisoformat(value)


def local_time(value: str, format: str = "%Y-%m-%d %H:%M") -> str:
    """Format a stored timestamp in the local time zone."""
    return parse_time(value).astimezone().strftime(format)


class State:
    """The arm records, provisioned records and audit log of primer."""

    def __init__(self, root: Path):
        """Use the state directory ROOT."""
        self.root = Path(root)
        self.arms = self.root / "arms"
        self.provisioned = self.root / "provisioned"
        self.events_file = self.root / "events.log"

    @contextmanager
    def locked(self):
        """Hold the exclusive state lock, creating the directories first."""
        for path in (self.root, self.arms, self.provisioned):
            paths.make_dirs(path)
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _read(self, path: Path) -> dict | None:
        try:
            data = json.loads(path.read_text())
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as e:
            # A damaged state file is ambiguous state: never guess.
            raise StateError(f"cannot read {path}: {e}") from None
        if not isinstance(data, dict):
            raise StateError(f"cannot read {path}: not a JSON object")
        return data

    def _write(self, path: Path, data: dict) -> None:
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f, indent=2, sort_keys=True)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _read_all(self, directory: Path) -> dict[str, dict]:
        records = {}
        for path in sorted(directory.glob("*.json")):
            data = self._read(path)
            if data is not None:  # removed since the directory was listed
                records[path.stem] = data
        return records

    @staticmethod
    def _file(directory: Path, name: str) -> Path:
        # Names may come from the command line: keep them inside the directory.
        if not NAME_RE.match(name):
            raise StateError(f"invalid machine name {name!r}")
        return directory / f"{name}.json"

    def read_arm(self, name: str) -> dict | None:
        """Return the arm record of NAME, if any."""
        return self._read(self._file(self.arms, name))

    def write_arm(self, name: str, data: dict) -> None:
        """Write the arm record of NAME."""
        self._write(self._file(self.arms, name), data)

    def remove_arm(self, name: str) -> bool:
        """Remove the arm record of NAME; return whether it existed."""
        try:
            self._file(self.arms, name).unlink()
            return True
        except FileNotFoundError:
            return False

    def all_arms(self) -> dict[str, dict]:
        """Return all arm records by machine name."""
        return self._read_all(self.arms)

    def read_provisioned(self, name: str) -> dict | None:
        """Return the provisioned record of NAME, if any."""
        return self._read(self._file(self.provisioned, name))

    def write_provisioned(self, name: str, data: dict) -> None:
        """Write the provisioned record of NAME."""
        self._write(self._file(self.provisioned, name), data)

    def all_provisioned(self) -> dict[str, dict]:
        """Return all provisioned records by machine name."""
        return self._read_all(self.provisioned)

    def event(self, kind: str, machine: str, **fields) -> None:
        """Log an event and append it to the audit log (call under `locked`)."""
        log.info(
            "%s %s", kind, " ".join([machine, *(f"{k}={v}" for k, v in fields.items())])
        )
        record = {"time": timestamp(), "event": kind, "machine": machine, **fields}
        with open(self.events_file, "a") as f:
            f.write(json.dumps(record, sort_keys=True) + "\n")

    def events(self) -> list[dict]:
        """Return the entries of the audit log."""
        try:
            lines = self.events_file.read_text().splitlines()
        except FileNotFoundError:
            return []
        result = []
        for line in lines:
            try:
                result.append(json.loads(line))
            except ValueError:
                continue
        return result
