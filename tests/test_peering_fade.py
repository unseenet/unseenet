"""UN-RFC 0039 section 8 (draft, #230): agreed peers that go quiet - quiet after a day (no
longer counted against max_auto_peers), asleep after peer_quiet_days (said once), removed
after peer_remove_days only when no longer announced - and agreed peers whose offers
mostly fail the checks, dropped and declined. Peers the operator added are never removed."""

import time
from datetime import datetime, timezone

from unseenet.core import crypto
from unseenet.core.store import Store
from unseenet.node import agreed, autopeers, fading
from unseenet.node import peering_requests as pr
from unseenet.node.server import Node, NodeConfig

DAY = 86400.0


def node(tmp_path):
    n = Node(Store(), NodeConfig(min_pow=8))
    n.data_dir = tmp_path
    return n


def test_states_and_who_counts(tmp_path):
    n = node(tmp_path)
    key = crypto.Identity.generate().key_text
    e = agreed.add(tmp_path, key, "127.0.0.1:9", by="agreement")
    now = time.time()
    n.contact[key] = now - 0.5 * DAY
    assert fading.state(n, e, now) == "active" and fading.counting(n, [e], now) == [e]
    n.contact[key] = now - 2 * DAY
    assert fading.state(n, e, now) == "quiet" and fading.counting(n, [e], now) == []
    n.contact[key] = now - 8 * DAY
    assert fading.state(n, e, now) == "asleep"
    n.contact[key] = now - 31 * DAY
    assert fading.state(n, e, now) == "gone"
    n.contact.clear()                                     # never seen: from the agreement
    assert fading.state(n, e, now) == "active"


async def test_the_round(tmp_path, monkeypatch):
    n = node(tmp_path)
    gone, mine, announced = (crypto.Identity.generate().key_text for _ in range(3))
    agreed.add(tmp_path, gone, "127.0.0.1:9", by="agreement")
    agreed.add(tmp_path, mine, "127.0.0.1:9", by="operator")
    agreed.add(tmp_path, announced, "127.0.0.1:9", by="agreement")
    old = time.time() - 40 * DAY
    for k in (gone, mine, announced):
        n.contact[k] = old
    monkeypatch.setattr(fading.Fader, "_announced", lambda self, key: key == announced)
    async def no_drop(*a, **kw):
        return None
    monkeypatch.setattr(pr, "drop", no_drop)
    f = fading.Fader(n)
    done = dict(await f.run_once())
    assert done == {gone: "removed", mine: "told", announced: "told"}
    assert {e["key"] for e in agreed.read(tmp_path)} == {mine, announced}   # kept: yours, announced
    assert fading.read_contact(tmp_path)[mine] == old                      # the book is kept
    assert await f.run_once() == []                                        # told once


async def test_a_peer_sending_rubbish_is_dropped(tmp_path, monkeypatch):
    n = node(tmp_path)
    key = crypto.Identity.generate().key_text
    e = agreed.add(tmp_path, key, "127.0.0.1:9", "rubbish", by="agreement")
    async def no_drop(*a, **kw):
        return None
    monkeypatch.setattr(pr, "drop", no_drop)
    for i in range(120):
        fading.note_offer(n, "rubbish", "signature" if i % 4 else None)    # 3 of 4 bad
    for i in range(500):
        fading.note_offer(n, "fine", "group" if i % 2 else None)           # not carried: not bad
    assert fading.misbehaving(n, "rubbish") and not fading.misbehaving(n, "fine")
    assert dict(await fading.Fader(n).run_once()) == {key: "dropped"}
    assert agreed.read(tmp_path) == [] and key in agreed.declined(tmp_path)


def test_offers_are_counted_when_a_peer_pushes():
    from unseenet.core.article import ArticleError
    n = Node(Store(), NodeConfig(min_pow=8))
    try:
        n.accept(b"not an article", source="eve", from_peer=True)
    except ArticleError:
        pass
    day = time.strftime("%Y-%m-%d", time.gmtime())
    assert n.offers[("eve", day)] == (1, 1)
