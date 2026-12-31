"""UN-RFC 0039 (draft, #230): peering agreements between nodes - asked on the connection
after the key handshake, answered accepted / pending / declined / not taking, both sides
adding each other on "accepted", the operator deciding under peering = "ask", and an
agreement ended from either side; then articles flow both ways without a restart."""

import asyncio

import pytest

from unseenet.cli.node import node_main
from unseenet.core import crypto
from unseenet.core.article import new_article
from unseenet.core.groups import make_manifest
from unseenet.core.store import Store
from unseenet.nntp import Client
from unseenet.node import agreed
from unseenet.node import peering_requests as pr
from unseenet.node.server import Node, NodeConfig

BITS = 8


async def node(tmp_path, name, **kw):
    n = Node(Store(), NodeConfig(name=name, min_pow=BITS, forward_delay=(0, 0),
                                 require_peer_auth=True, **kw), key=crypto.Identity.generate())
    server = await n.serve("127.0.0.1", 0)
    n.address = f"127.0.0.1:{server.sockets[0].getsockname()[1]}"
    n.data_dir = tmp_path / name
    n.data_dir.mkdir()
    return n, server


async def test_accepted_both_add_each_other_and_articles_flow(tmp_path):
    a, sa = await node(tmp_path, "a")
    b, sb = await node(tmp_path, "b")
    code, text = await pr.ask(a, b.address, b.key.key_text)
    assert code == pr.ACCEPTED, text
    assert [e["key"] for e in agreed.read(a.data_dir)] == [b.key.key_text]
    assert [e["key"] for e in agreed.read(b.data_dir)] == [a.key.key_text]
    assert agreed.read(b.data_dir)[0]["by"] == "agreement"
    assert (await pr.ask(a, b.address, b.key.key_text))[0] == pr.ACCEPTED     # again: the same
    sups = [agreed.Supervisor(n, n.data_dir, check_every=0.05) for n in (a, b)]
    runs = [asyncio.create_task(s.run_forever()) for s in sups]
    try:
        for _ in range(100):
            if a.peers() and b.peers():
                break
            await asyncio.sleep(0.05)
        owner = crypto.Identity.generate()
        manifest = make_manifest(owner, "dk.snak", "open", pow_bits=BITS)
        a.accept(manifest.to_bytes())
        to_b = new_article(manifest.group, "Til B", "fra A\n", from_name="A").finalize(owner, BITS)
        a.accept(to_b.to_bytes())
        for _ in range(200):
            if b.store.get(to_b.message_id):
                break
            await asyncio.sleep(0.05)
        assert b.store.get(to_b.message_id)
        to_a = new_article(manifest.group, "Til A", "fra B\n", from_name="B").finalize(owner, BITS)
        b.accept(to_a.to_bytes())
        for _ in range(200):
            if a.store.get(to_a.message_id):
                break
            await asyncio.sleep(0.05)
        assert a.store.get(to_a.message_id)                                    # both ways

        assert await pr.drop(a, b.address, b.key.key_text) == pr.DROPPED
        assert agreed.read(a.data_dir) == [] and agreed.read(b.data_dir) == []
    finally:
        for r in runs:
            r.cancel()
        for s in sups:
            s.stop()
        sa.close()
        sb.close()


async def test_the_operator_decides_under_ask(tmp_path, capsys):
    a, sa = await node(tmp_path, "a")
    b, sb = await node(tmp_path, "b", peering="ask")
    assert (await pr.ask(a, b.address, b.key.key_text, note="Hej fra a"))[0] == pr.PENDING
    assert agreed.read(a.data_dir) == [] and agreed.read(b.data_dir) == []
    assert agreed.pending(b.data_dir)[a.key.key_text]["note"] == "Hej fra a"
    with pytest.raises(SystemExit):
        node_main(["--data", str(b.data_dir), "--pending-peers"])
    assert "Hej fra a" in capsys.readouterr().out
    with pytest.raises(SystemExit) as out:
        node_main(["--data", str(b.data_dir), "--approve-peer", a.key.key_text])
    assert out.value.code == 0
    assert [e["key"] for e in agreed.read(b.data_dir)] == [a.key.key_text]
    b.set_agreed([agreed.as_peer(e) for e in agreed.read(b.data_dir)])        # as the node would
    assert (await pr.ask(a, b.address, b.key.key_text))[0] == pr.ACCEPTED     # learnt on asking
    assert [e["key"] for e in agreed.read(a.data_dir)] == [b.key.key_text]
    sa.close()
    sb.close()


async def test_declined_off_full_and_the_wrong_address(tmp_path):
    a, sa = await node(tmp_path, "a")
    b, sb = await node(tmp_path, "b", peering="ask")
    await pr.ask(a, b.address, b.key.key_text)
    agreed.decline(b.data_dir, a.key.key_text, "not now")
    code, text = await pr.ask(a, b.address, b.key.key_text)
    assert code == pr.DECLINED and "not now" in text
    assert a.key.key_text not in agreed.pending(b.data_dir)
    assert b.key.key_text in agreed.declined(a.data_dir)                       # remembered here too

    c, sc = await node(tmp_path, "c", peering="off")
    assert (await pr.ask(a, c.address, c.key.key_text))[0] == pr.NOT_TAKING
    d, sd = await node(tmp_path, "d", max_auto_peers=0)
    assert (await pr.ask(a, d.address, d.key.key_text))[1].endswith("no free place now")
    e, se = await node(tmp_path, "e")
    liar_address = a.address
    code, text = await pr.ask(c, e.address, e.key.key_text, own_address=liar_address)   # c says a's address
    assert code == pr.NOT_TAKING and "does not reach that key" in text
    assert agreed.read(e.data_dir) == []
    for s in (sa, sb, sc, sd, se):
        s.close()


async def test_one_agreed_peer_per_operator(tmp_path, monkeypatch):
    a, sa = await node(tmp_path, "a")
    a2, sa2 = await node(tmp_path, "a2")
    b, sb = await node(tmp_path, "b")
    same = crypto.Identity.generate().key_text
    monkeypatch.setattr(pr, "_operator", lambda node, key: same if key in (a.key.key_text, a2.key.key_text) else None)
    assert (await pr.ask(a, b.address, b.key.key_text))[0] == pr.ACCEPTED
    code, text = await pr.ask(a2, b.address, b.key.key_text)
    assert code == pr.NOT_TAKING and "operator" in text
    for s in (sa, sa2, sb):
        s.close()


async def test_a_proven_key_is_not_a_peer(tmp_path):
    """282: the key is known for XUN-PEERING, but pushes are still refused."""
    from unseenet.node.peering import authenticate_with_key
    a, sa = await node(tmp_path, "a")
    b, sb = await node(tmp_path, "b")
    client = await Client.connect(b.address)
    await client.fetch_capabilities()
    assert client.capability("UNSEENET-PEERING") is not None
    assert await authenticate_with_key(client, a.key, b.key.public_key, proven_ok=True) == 282
    code, _ = await client.command("CHECK <x@y>")
    assert code == 480
    code, _ = await client.command("XUN-PEERING STATUS")
    assert code == pr.NOT_TAKING
    await client.quit()
    client = await Client.connect(b.address)
    code, _ = await client.command("XUN-PEERING STATUS")
    assert code == 480                                                         # not proven
    await client.quit()
    sa.close()
    sb.close()
