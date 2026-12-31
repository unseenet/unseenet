"""Agreed peers: peers kept in the node's own state, changed while it runs (#230).

A node's configured peers (``[[peer]]`` in ``node.toml``, UN-RFC 0005 section 5.1) are
read once, at start. Agreed peers are kept in ``peers.json`` in the data directory -
added by the operator with ``unseenet-node --add-peer``, or by an agreement between two
nodes (UN-RFC 0039, draft) - and the running node follows that file: a peer added there
is fed and pulled from within seconds, a peer removed stops, without a restart.
Configured peers always win: an agreed peer with a configured peer's key or name is
left out.

Belongs here: the file (reading, writing, adding, removing) and the supervisor that
starts and stops the feeds of agreed peers. Not here: feeding (``peering.py``), pulling
(``pulling.py``), which peers a node merges (``Node.peers``).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from ..core import crypto, transport
from .server import PeerConfig

log = logging.getLogger("unseenet.agreed")

PEERS_FILE = "peers.json"
CHECK_EVERY = 5.0              # seconds between looks at peers.json
BY = ("operator", "agreement")  # who added a peer: the operator, or an agreement (0039)


class PeersProblem(ValueError):
    pass


def _path(data_dir: Path) -> Path:
    return Path(data_dir) / PEERS_FILE


def read(data_dir: Path) -> list[dict]:
    """The agreed peers in ``peers.json``, each ``{"key", "address", "name", "by",
    "since"}``; [] without the file. A broken file is read as no peers (and said)."""
    path = _path(data_dir)
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        log.warning("%s cannot be read (%s): no agreed peers until it is fixed", path, exc)
        return []
    out = []
    for e in data.get("peers", []) if isinstance(data, dict) else []:
        try:
            out.append(check(e))
        except PeersProblem as exc:
            log.warning("an agreed peer in %s is left out: %s", path, exc)
    return out


def check(e) -> dict:
    """One entry, checked: a node key, an address a node can reach, a name."""
    if not isinstance(e, dict):
        raise PeersProblem("not an object")
    try:
        crypto.key_from_text(str(e.get("key", "")))
    except crypto.CryptoError as exc:
        raise PeersProblem(f"not a node key: {e.get('key')!r}") from exc
    try:
        transport.connect_target(str(e.get("address", "")))
    except transport.AddressProblem as exc:
        raise PeersProblem(f"not an address: {e.get('address')!r}") from exc
    by = e.get("by", "operator")
    if by not in BY:
        raise PeersProblem(f"by is one of {', '.join(BY)}")
    name = str(e.get("name") or "")[:64].strip() or default_name(e["key"])
    return {"key": e["key"], "address": e["address"], "name": name, "by": by,
            "since": str(e.get("since") or "")}


def default_name(key: str) -> str:
    """``agreed-<the first 8 characters of the key>``: a local label only."""
    return "agreed-" + key.partition(":")[2][:8]


def write(data_dir: Path, peers: list[dict]) -> None:
    """Write ``peers.json`` at once (a new file renamed over the old), mode 600."""
    path = _path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".peers-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump({"v": 1, "peers": peers}, f, indent=1, sort_keys=True)
            f.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def add(data_dir: Path, key: str, address: str, name: str = "", by: str = "operator") -> dict:
    """Add an agreed peer (or change its address and name). Returns the entry."""
    entry = check({"key": key, "address": address, "name": name, "by": by,
                   "since": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    peers = [p for p in read(data_dir) if p["key"] != key]
    peers.append(entry)
    write(data_dir, peers)
    return entry


def remove(data_dir: Path, key: str) -> bool:
    """Remove an agreed peer. True if it was there."""
    peers = read(data_dir)
    left = [p for p in peers if p["key"] != key]
    if len(left) == len(peers):
        return False
    write(data_dir, left)
    return True


def as_peer(e: dict) -> PeerConfig:
    """An agreed peer as the node feeds and pulls from it: every group, by its key."""
    return PeerConfig(name=e["name"], address=e["address"], key=e["key"])


class Supervisor:
    """Follows ``peers.json`` while the node runs: hands the node its agreed peers
    (``Node.set_agreed``) and starts or stops a feed and a pull for each."""

    def __init__(self, node, data_dir: Path, socks_port: int | None = None,
                 check_every: float = CHECK_EVERY):
        self.node, self.data_dir, self.socks_port = node, Path(data_dir), socks_port
        self.check_every = check_every
        self.tasks: dict[str, list[asyncio.Task]] = {}
        self._seen: float | None = None

    def _mtime(self) -> float | None:
        try:
            return _path(self.data_dir).stat().st_mtime
        except OSError:
            return None

    def reload(self) -> list[PeerConfig]:
        """Read the file again and make the node and the feeds follow it."""
        from .peering import Feeder
        from .pulling import Puller
        self.node.set_agreed([as_peer(e) for e in read(self.data_dir)])
        wanted = {p.name: p for p in self.node.agreed_peers()}
        for name in list(self.tasks):
            if name not in wanted:
                for t in self.tasks.pop(name):
                    t.cancel()
                self.node.store.drop_queue(name)
                log.info("agreed peer %s removed: no longer fed or pulled from", name)
        for name, peer in wanted.items():
            if name not in self.tasks:
                self.tasks[name] = [
                    asyncio.create_task(Feeder(self.node, peer, self.socks_port).run_forever()),
                    asyncio.create_task(Puller(self.node, peer, self.socks_port).run_forever())]
                log.info("agreed peer %s (%s) added: fed and pulled from", name, peer.address)
        return list(wanted.values())

    async def run_forever(self) -> None:
        while True:
            m = self._mtime()
            if m != self._seen:
                self._seen = m
                try:
                    self.reload()
                except Exception:  # noqa: BLE001 - the node keeps running; said
                    log.exception("agreed peers could not be loaded")
            await asyncio.sleep(self.check_every)

    def stop(self) -> None:
        for tasks in self.tasks.values():
            for t in tasks:
                t.cancel()
        self.tasks.clear()
