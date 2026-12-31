"""Whom a node asks to peer, by itself (UN-RFC 0039 section 6, draft; #230).

A node pulls from a few announced nodes (UN-RFC 0055 section 5.5). That pull is the
trial: a node that answered with the key it announced and gave articles that passed the
checks on ``peer_after_days`` different days (3 by default) may be asked to peer, so
that the two push to each other. A node asks at most one a day, only while it has fewer
than ``max_auto_peers`` agreed peers, never twice the same operator, and never a node
that declined it lately.

Belongs here: the trial book (``trial.json`` in the data directory: the days each
announced node was pulled from well), choosing whom to ask, and asking once a day. Not
here: the request itself (``peering_requests.py``), the pulling (``autopeers.py``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..core import announcements as an
from ..core import carrying as ca
from . import agreed
from . import peering_requests as pr

log = logging.getLogger("unseenet.asking")

TRIAL_FILE = "trial.json"
KEEP_DAYS = 14               # days of trial kept per node
ASK_EVERY = 86400.0          # at most one request a day


def _path(data_dir: Path) -> Path:
    return Path(data_dir) / TRIAL_FILE


def trial(data_dir: Path) -> dict[str, list[str]]:
    """Node key -> the UTC days (``YYYY-MM-DD``) it was pulled from well."""
    try:
        data = json.loads(_path(data_dir).read_text())
    except (OSError, ValueError):
        return {}
    return {k: [d for d in v if isinstance(d, str)] for k, v in data.items()
            if isinstance(v, list)} if isinstance(data, dict) else {}


def note_pulled(data_dir: Path, key: str, when: datetime | None = None) -> None:
    """A good pull from ``key`` today: one more day of trial (once per day)."""
    when = when or datetime.now(timezone.utc)
    book = trial(data_dir)
    days = sorted({*book.get(key, []), when.strftime("%Y-%m-%d")})
    newest = datetime.strptime(days[-1], "%Y-%m-%d")
    oldest = (newest - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    book[key] = [d for d in days if d >= oldest]
    book = {k: v for k, v in book.items() if v}
    path = _path(data_dir)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(book, indent=1, sort_keys=True) + "\n")
    tmp.replace(path)


def overlaps(ours: list[str], theirs: list[str]) -> bool:
    """Whether two pattern lists (UN-RFC 0055 section 3) share more than the network's own
    groups: either carries everything, or a hierarchy one names the other carries."""
    def names(patterns):
        return [p.rstrip("*").rstrip(".") for p in patterns if not p.startswith("!")]
    if "*" in ours or "*" in theirs:
        return True
    return any(n and (ca.matches(theirs, n) or ca.matches(theirs, n + ".x")) for n in names(ours)) \
        or any(n and (ca.matches(ours, n) or ca.matches(ours, n + ".x")) for n in names(theirs))


def whom_to_ask(node, now: datetime | None = None) -> list[an.Announcement]:
    """The announced nodes this node may ask now, best first (section 6): pulled from
    well on enough days, carrying something in common, not a peer, not waiting, not
    declined lately, and of another operator than every agreed peer."""
    from .autopeers import held_announcements
    data = node.data_dir
    if data is None or node.config.peering == "off":
        return []
    now = now or datetime.now(timezone.utc)
    from .fading import counting
    by_agreement = [e for e in agreed.read(data) if e["by"] == "agreement"]
    if len(counting(node, by_agreement)) >= node.config.max_auto_peers:   # quiet ones do not (8)
        return []
    held = an.newest(held_announcements(node), now)
    taken_ops = {(held[e["key"]].operator if e["key"] in held and held[e["key"]].operator
                  else e["key"]) for e in by_agreement}
    peers = {p.key for p in node.peers()} | {e["key"] for e in agreed.read(data)}
    skip = peers | set(agreed.declined(data)) | set(agreed.pending(data))
    ours = ca.read_carries({"carries": node.carries_info()})
    book = trial(data)
    out = []
    for key, days in book.items():
        a = held.get(key)
        if a is None or key in skip or key == node.key.key_text:
            continue
        if len(days) < node.config.peer_after_days:
            continue
        if (a.operator or key) in taken_ops:
            continue
        if not overlaps(ours, ca.read_carries({"carries": a.carries})):
            continue
        out.append((len(days), a))
    return [a for _, a in sorted(out, key=lambda x: (-x[0], x[1].key))]


class Asker:
    """Asks one announced node a day to peer, as long as there is room (section 6)."""

    def __init__(self, node, socks_port: int | None = None, every: float = ASK_EVERY):
        self.node, self.socks_port, self.every = node, socks_port, every

    async def run_once(self) -> tuple[str, int] | None:
        """Ask the best candidate, if any. Returns (key, answer) or None."""
        from ..core import transport
        for a in whom_to_ask(self.node):
            usable = transport.usable([a.address, *a.addresses])
            if not usable:
                continue
            try:
                code, text = await pr.ask(self.node, usable[0].plain(), a.key, self.socks_port)
            except Exception as exc:  # noqa: BLE001 - another day
                log.info("could not ask %s (%s) to peer: %s", a.name, a.key, exc)
                return a.key, 0
            log.info("asked %s (%s) to peer: %s %s", a.name, a.key, code, text)
            return a.key, code
        return None

    async def run_forever(self) -> None:
        await asyncio.sleep(random.uniform(600, 3600))     # after a few pulls
        while True:
            try:
                await self.run_once()
            except Exception:  # noqa: BLE001 - never let this stop the node
                log.exception("asking to peer failed")
            await asyncio.sleep(self.every * random.uniform(0.8, 1.2))
