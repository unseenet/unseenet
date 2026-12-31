"""Agreed peers that go quiet, and agreed peers that misbehave (UN-RFC 0039 section 8,
draft; #230).

A peer is alive when this node has had a connection with it, either way, with the right
key. An agreed peer without contact for a day is **quiet** (it no longer counts against
``max_auto_peers``), for ``peer_quiet_days`` (7) **asleep** (said once), and for
``peer_remove_days`` (30) and no longer announced it is **removed** - a node offline for
an ordinary reason, still announced, is kept. A peer whose offers mostly fail the checks
- more than half of at least 100 in a day - is dropped and not asked again for 30 days.
Only agreed peers (``by: agreement``) fade; peers the operator added or configured are
never removed - their operator is told instead.

Belongs here: the contact book (``peer_contact.json``), the states, the daily round
(``Fader``), and counting bad offers per peer. Not here: the agreements themselves
(``peering_requests.py``, ``agreed.py``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from . import agreed

log = logging.getLogger("unseenet.fading")

CONTACT_FILE = "peer_contact.json"
DAY = 86400.0
QUIET_DAYS = 1
BAD_MIN, BAD_SHARE = 100, 0.5           # at least 100 offers in a day, more than half bad
# refusals that say the article is broken or forged, not that this node chose otherwise
BAD_REASONS = frozenset({"syntax", "signature", "ripening", "postage", "size", "date"})


def _path(data_dir: Path) -> Path:
    return Path(data_dir) / CONTACT_FILE


def read_contact(data_dir: Path) -> dict[str, float]:
    try:
        data = json.loads(_path(data_dir).read_text())
    except (OSError, ValueError):
        return {}
    return {k: float(v) for k, v in data.items() if isinstance(v, (int, float))} \
        if isinstance(data, dict) else {}


def save_contact(data_dir: Path, contact: dict[str, float]) -> None:
    path = _path(data_dir)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(contact, indent=1, sort_keys=True) + "\n")
    tmp.replace(path)


def last_contact(node, entry: dict) -> float:
    """When this node last had a connection with an agreed peer; without any, when the
    agreement was made."""
    seen = node.contact.get(entry["key"])
    if seen is None and node.data_dir is not None:
        seen = read_contact(node.data_dir).get(entry["key"])
    if seen is None:
        try:
            seen = datetime.fromisoformat(entry["since"]).timestamp()
        except (ValueError, KeyError, TypeError):
            seen = time.time()
    return seen


def state(node, entry: dict, now: float | None = None) -> str:
    """``active``, ``quiet``, ``asleep`` or ``gone`` (removable, if also not announced)."""
    now = time.time() if now is None else now
    days = (now - last_contact(node, entry)) / DAY
    if days >= node.config.peer_remove_days:
        return "gone"
    if days >= node.config.peer_quiet_days:
        return "asleep"
    if days >= QUIET_DAYS:
        return "quiet"
    return "active"


def counting(node, entries: list[dict], now: float | None = None) -> list[dict]:
    """The agreed peers that count against ``max_auto_peers``: the active ones."""
    return [e for e in entries if state(node, e, now) == "active"]


def note_offer(node, source: str | None, reason: str | None) -> None:
    """Count an article an agreed peer offered: ``reason`` None when taken, else why it
    was refused. Called from the acceptance pipeline."""
    if not source:
        return
    day = time.strftime("%Y-%m-%d", time.gmtime())
    offers, bad = node.offers.get((source, day), (0, 0))
    node.offers[(source, day)] = (offers + 1, bad + (1 if reason in BAD_REASONS else 0))
    if len(node.offers) > 1000:                      # yesterday's and older go
        node.offers = {k: v for k, v in node.offers.items() if k[1] == day}


def misbehaving(node, name: str) -> bool:
    day = time.strftime("%Y-%m-%d", time.gmtime())
    offers, bad = node.offers.get((name, day), (0, 0))
    return offers >= BAD_MIN and bad > offers * BAD_SHARE


class Fader:
    """The daily round over the agreed peers: told once when asleep, removed when gone and
    no longer announced, dropped when misbehaving (section 8)."""

    def __init__(self, node, socks_port: int | None = None, every: float = 3600.0):
        self.node, self.socks_port, self.every = node, socks_port, every
        self.told: set[str] = set()

    def _announced(self, key: str) -> bool:
        from ..core import announcements as an
        from .autopeers import held_announcements
        return key in an.newest(held_announcements(self.node), datetime.now(timezone.utc))

    async def run_once(self, now: float | None = None) -> list[tuple[str, str]]:
        """One round. Returns (key, what was done) for each peer acted on."""
        from . import peering_requests as pr
        node, data = self.node, self.node.data_dir
        if data is None:
            return []
        if node.contact:
            book = read_contact(data)
            book.update(node.contact)
            save_contact(data, book)
        done = []
        for e in agreed.read(data):
            if misbehaving(node, e["name"]):
                if e["by"] == "agreement":
                    agreed.decline(data, e["key"], "most of its articles failed the checks")
                    await pr.drop(node, e["address"], e["key"], self.socks_port)
                    log.warning("agreed peer %s dropped: most of what it sent failed the checks",
                                e["name"])
                    done.append((e["key"], "dropped"))
                elif e["key"] not in self.told:
                    self.told.add(e["key"])
                    log.warning("peer %s sends mostly articles that fail the checks", e["name"])
                continue
            s = state(node, e, now)
            if s == "gone" and e["by"] == "agreement" and not self._announced(e["key"]):
                agreed.remove(data, e["key"])
                await pr.drop(node, e["address"], e["key"], self.socks_port)
                log.info("agreed peer %s removed: silent for %d days and no longer announced",
                         e["name"], node.config.peer_remove_days)
                done.append((e["key"], "removed"))
            elif s in ("asleep", "gone") and e["key"] not in self.told:
                self.told.add(e["key"])
                log.warning("peer %s has not answered for %d days", e["name"],
                            node.config.peer_quiet_days)
                done.append((e["key"], "told"))
            elif s in ("active", "quiet"):
                self.told.discard(e["key"])
        return done

    async def run_forever(self) -> None:
        while True:
            await asyncio.sleep(self.every)
            try:
                await self.run_once()
            except Exception:  # noqa: BLE001 - never let this stop the node
                log.exception("the round over agreed peers failed")
