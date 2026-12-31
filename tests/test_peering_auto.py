"""UN-RFC 0039 sections 6-7 (draft, #230): whom a node asks to peer by itself - only nodes
it pulled from well on enough days, carrying something in common, not a peer, not
declined, never twice one operator, and only while there is room - and one source from
the signed node list that is not chosen at random."""

from datetime import datetime, timedelta, timezone

import pytest

from unseenet.core import announcements as an
from unseenet.core import crypto
from unseenet.core.store import Store
from unseenet.node import agreed, asking, autopeers
from unseenet.node import peering_requests as pr
from unseenet.node.server import Node, NodeConfig

BITS = 8
NOW = datetime(2027, 1, 10, 12, tzinfo=timezone.utc)


def ann(key, address="127.0.0.1:9", operator=None, groups=("*",)):
    return an.Announcement(key=key, address=address, name="n-" + key[8:12], carries={"groups": list(groups)},
                           date=NOW - timedelta(days=1), operator=operator)


def test_the_trial_book(tmp_path):
    key = crypto.Identity.generate().key_text
    for d in (0, 0, 1, 2, 20):
        asking.note_pulled(tmp_path, key, NOW - timedelta(days=d))
    assert asking.trial(tmp_path)[key] == ["2027-01-08", "2027-01-09", "2027-01-10"]   # once a day, 14 kept


def test_carrying_something_in_common():
    assert asking.overlaps(["*"], ["dk.*"]) and asking.overlaps(["alt.*"], ["*"])
    assert asking.overlaps(["dk.*", "alt.*"], ["alt.*"])
    assert not asking.overlaps(["dk.*"], ["palaestina.*"])
    assert not asking.overlaps(["dk.*", "!dk.politik.*"], ["se.*"])


def test_whom_a_node_asks(tmp_path, monkeypatch):
    node = Node(Store(), NodeConfig(min_pow=BITS))
    node.data_dir = tmp_path
    ok, young, peer, mate, other = (crypto.Identity.generate().key_text for _ in range(5))
    op = crypto.Identity.generate().key_text
    held = [ann(ok), ann(young), ann(peer), ann(mate, operator=op), ann(other, groups=["palaestina.*"])]
    monkeypatch.setattr(autopeers, "held_announcements", lambda n: held)
    monkeypatch.setattr(an, "newest", lambda xs, now: {a.key: a for a in xs})
    for k in (ok, peer, mate, other):
        for d in range(3):
            asking.note_pulled(tmp_path, k, NOW - timedelta(days=d))
    asking.note_pulled(tmp_path, young, NOW)
    agreed.add(tmp_path, peer, "127.0.0.1:2", by="agreement")
    monkeypatch.setattr(node, "carries_info", lambda: {"groups": ["dk.*"]})
    keys = [a.key for a in asking.whom_to_ask(node, NOW)]
    assert keys == sorted([ok, mate])                 # not too young, not a peer, not palaestina
    # the agreed peer's operator is the mate's: one per operator
    monkeypatch.setattr(an, "newest", lambda xs, now: {a.key: (ann(peer, operator=op) if a.key == peer else a) for a in xs})
    assert [a.key for a in asking.whom_to_ask(node, NOW)] == [ok]
    agreed.decline(tmp_path, ok, "no")
    assert asking.whom_to_ask(node, NOW) == []
    node.config.max_auto_peers = 1                    # full
    agreed.add(tmp_path, other, "127.0.0.1:3", by="agreement")
    assert asking.whom_to_ask(node, NOW) == []
    node.config.peering = "off"
    assert asking.whom_to_ask(node, NOW) == []


async def test_the_asker_asks_and_both_agree(tmp_path, monkeypatch):
    monkeypatch.setenv("UNSEENET_TEST_ADDRESSES", "1")                 # nodes on 127.0.0.1
    nodes = []
    for name in ("a", "b"):
        n = Node(Store(), NodeConfig(name=name, min_pow=BITS, require_peer_auth=True), key=crypto.Identity.generate())
        server = await n.serve("127.0.0.1", 0)
        n.address = f"127.0.0.1:{server.sockets[0].getsockname()[1]}"
        n.data_dir = tmp_path / name
        n.data_dir.mkdir()
        nodes.append((n, server))
    (a, sa), (b, sb) = nodes
    monkeypatch.setattr(autopeers, "held_announcements", lambda n: [ann(b.key.key_text, b.address)])
    monkeypatch.setattr(an, "newest", lambda xs, now: {x.key: x for x in xs})
    asking.note_pulled(a.data_dir, b.key.key_text)
    assert await asking.Asker(a).run_once() is None              # one day is not enough
    for d in (1, 2):
        asking.note_pulled(a.data_dir, b.key.key_text, datetime.now(timezone.utc) - timedelta(days=d))
    assert await asking.Asker(a).run_once() == (b.key.key_text, pr.ACCEPTED)
    assert [e["key"] for e in agreed.read(a.data_dir)] == [b.key.key_text]
    assert [e["key"] for e in agreed.read(b.data_dir)] == [a.key.key_text]
    assert await asking.Asker(a).run_once() is None              # a peer now: not again
    sa.close()
    sb.close()


def test_one_source_from_the_node_list(monkeypatch):
    node = Node(Store(), NodeConfig(min_pow=BITS))
    keys = [crypto.Identity.generate().key_text for _ in range(6)]
    pool = [(ann(k), "127.0.0.1:9") for k in keys]
    monkeypatch.setattr(autopeers, "candidates", lambda n, now, shunned=frozenset(): pool)
    monkeypatch.setattr(autopeers, "listed_keys", lambda: {keys[5]})
    ap = autopeers.AutoPeers(node, None, count=3)
    monkeypatch.setattr(autopeers.random, "shuffle", lambda xs: None)    # never the listed one by chance
    chosen = ap.choose()
    assert keys[5] in chosen and len(chosen) == 3
