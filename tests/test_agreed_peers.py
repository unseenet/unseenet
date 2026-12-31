"""#230: agreed peers - kept in peers.json in the node's data directory, added and removed
with unseenet-node --add-peer / --remove-peer, and followed by a running node without a
restart; configured peers in node.toml always win."""

import asyncio
import json
import os

import pytest

from unseenet.cli.node import node_main
from unseenet.core import crypto
from unseenet.core.article import new_article
from unseenet.core.groups import make_manifest
from unseenet.core.store import Store
from unseenet.node import agreed
from unseenet.node.server import Node, NodeConfig, PeerConfig

BITS = 8
ONION = "x" * 56 + ".onion"


def test_the_file(tmp_path):
    key = crypto.Identity.generate().key_text
    assert agreed.read(tmp_path) == []
    e = agreed.add(tmp_path, key, ONION, "kvisten")
    assert e["name"] == "kvisten" and e["by"] == "operator" and e["since"]
    if os.name != "nt":                                              # no file modes there
        assert (tmp_path / "peers.json").stat().st_mode & 0o777 == 0o600
    agreed.add(tmp_path, key, "test:127.0.0.1:9")                    # the same key: changed
    (only,) = agreed.read(tmp_path)
    assert only["address"] == "test:127.0.0.1:9" and only["name"] == agreed.default_name(key)
    with pytest.raises(agreed.PeersProblem, match="node key"):
        agreed.add(tmp_path, "not-a-key", ONION)
    with pytest.raises(agreed.PeersProblem, match="address"):
        agreed.add(tmp_path, key, "")
    assert agreed.remove(tmp_path, key) and not agreed.remove(tmp_path, key)
    (tmp_path / "peers.json").write_text("{broken")
    assert agreed.read(tmp_path) == []                               # said, not a crash


def test_configured_peers_win():
    k1, k2 = crypto.Identity.generate().key_text, crypto.Identity.generate().key_text
    node = Node(Store(), NodeConfig(peers=[PeerConfig(name="bob", address="127.0.0.1:1", key=k1)]))
    node.set_agreed([PeerConfig(name="dup", address="127.0.0.1:2", key=k1),     # same key
                     PeerConfig(name="bob", address="127.0.0.1:3", key=k2),     # same name
                     PeerConfig(name="eve", address="127.0.0.1:4", key=k2)])
    assert [p.name for p in node.peers()] == ["bob", "eve"]
    assert node.peer_config("eve").address == "127.0.0.1:4"


def test_the_command_line(tmp_path, capsys):
    key = crypto.Identity.generate().key_text
    with pytest.raises(SystemExit) as out:
        node_main(["--data", str(tmp_path), "--add-peer", ONION])
    assert out.value.code == 2 and "--peer-key" in capsys.readouterr().err
    with pytest.raises(SystemExit) as out:
        node_main(["--data", str(tmp_path), "--add-peer", ONION, "--peer-key", key,
                   "--peer-name", "kvisten"])
    assert out.value.code == 0 and "within seconds" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        node_main(["--data", str(tmp_path), "--peers"])
    assert "kvisten" in capsys.readouterr().out
    with pytest.raises(SystemExit) as out:
        node_main(["--data", str(tmp_path), "--remove-peer", key])
    assert out.value.code == 0 and json.loads((tmp_path / "peers.json").read_text())["peers"] == []


async def test_a_running_node_follows_the_file(tmp_path):
    """Added in peers.json: fed within seconds, both ways once both have it; removed:
    the feed stops and its queue is forgotten - all without a restart."""
    a_key, b_key = crypto.Identity.generate(), crypto.Identity.generate()
    b = Node(Store(), NodeConfig(name="b", min_pow=BITS, forward_delay=(0, 0),
                                 require_peer_auth=True), key=b_key)
    server_b = await b.serve("127.0.0.1", 0)
    addr_b = f"127.0.0.1:{server_b.sockets[0].getsockname()[1]}"
    a = Node(Store(), NodeConfig(name="a", min_pow=BITS, forward_delay=(0, 0)), key=a_key)
    server_a = await a.serve("127.0.0.1", 0)
    addr_a = f"127.0.0.1:{server_a.sockets[0].getsockname()[1]}"
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    sup_a = agreed.Supervisor(a, tmp_path / "a", check_every=0.05)
    sup_b = agreed.Supervisor(b, tmp_path / "b", check_every=0.05)
    runs = [asyncio.create_task(sup_a.run_forever()), asyncio.create_task(sup_b.run_forever())]
    try:
        agreed.add(tmp_path / "b", a_key.key_text, addr_a, "a")      # b takes pushes from a
        agreed.add(tmp_path / "a", b_key.key_text, addr_b, "b")      # a feeds b
        for _ in range(100):
            if [p.name for p in a.peers()] == ["b"] and [p.name for p in b.peers()] == ["a"]:
                break
            await asyncio.sleep(0.05)
        owner = crypto.Identity.generate()
        manifest = make_manifest(owner, "dk.snak", "open", pow_bits=BITS)
        a.accept(manifest.to_bytes())                                # after: queued for b
        art = new_article(manifest.group, "Hej", "Uden genstart\n", from_name="A").finalize(owner, BITS)
        a.accept(art.to_bytes())
        for _ in range(200):
            if b.store.get(art.message_id):
                break
            await asyncio.sleep(0.05)
        assert b.store.get(art.message_id) == a.store.get(art.message_id)

        agreed.remove(tmp_path / "a", b_key.key_text)
        for _ in range(100):
            if not a.peers():
                break
            await asyncio.sleep(0.05)
        assert a.peers() == [] and sup_a.tasks == {}
        later = new_article(manifest.group, "Igen", "Ikke sendt\n", from_name="A").finalize(owner, BITS)
        a.accept(later.to_bytes())
        await asyncio.sleep(0.3)
        assert b.store.get(later.message_id) is None
    finally:
        for r in runs:
            r.cancel()
        sup_a.stop()
        sup_b.stop()
        server_a.close()
        server_b.close()
