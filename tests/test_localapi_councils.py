"""#841: councils in the local client API (UN-RFC 0046 section 4.26) - a genesis and who
still has to sign, signing it, the council in plain fields, and acting in it, with the
same checks as ``unseenet council``."""

import pytest

import unseenet.client.session as sess
from unseenet.client.localapi import LocalAPI
from unseenet.client.localapi import server as srv
from unseenet.client.localapi.api import NotFound
from unseenet.client.session import Session, SessionError
from unseenet.core.store import Store
from unseenet.core.vault import Vault
from unseenet.node.server import Node, NodeConfig

KDF = {"ops": 1, "mem": 8192 * 1024}


@pytest.fixture
async def net(tmp_path, monkeypatch):
    monkeypatch.setattr(sess, "DEFAULT_POW", 10)
    node = Node(Store(), NodeConfig(min_pow=8, forward_delay=(0, 0)))
    server = await node.serve("127.0.0.1", 0)
    addr = f"127.0.0.1:{server.sockets[0].getsockname()[1]}"
    made = []

    def person(name):
        p = Session(Vault.open(tmp_path / f"{name}.vault", "pw", **KDF), status=lambda *_: None)
        p.new_identity(name, name.title())
        p.add_node(addr)
        made.append(p)
        return p
    yield person
    for p in made:
        await p.close()
    server.close()


async def test_a_council_through_the_api(net):
    a, b, c = net("andreas"), net("bente"), net("carl")
    keys = [x.identity().key_text for x in (a, b)]
    gid, body = a.council_genesis("dk.raad", "open", keys, founding_years=1)
    api_a, api_b, api_c = LocalAPI(session=a), LocalAPI(session=b), LocalAPI(session=c)
    with pytest.raises(NotFound):
        await api_a.council(gid)
    seen = await api_c.council_post({"group": gid, "action": "preview", "body": body})
    assert seen["posted"] is None and not seen["ok"] and "not one of its members" in seen["why"]
    seen = await api_a.council_post({"group": gid, "action": "preview", "body": body})
    assert seen["ok"] and seen["council"]["summary"][0] == "A council of 2: all full members."
    with pytest.raises(NotFound):
        await api_a.council(gid)                          # a preview posts nothing
    got = await api_a.council_post({"group": gid, "action": "sign", "body": body})
    assert got["posted"] and "every member" in got["text"]
    shown = await api_b.council(gid)
    assert shown["counts"] is False and shown["missing"] == [b.identity().key_text]
    assert shown["summary"] == ["Not a council yet: 1 of 2 members have signed.",
                                "Still to sign: you."]
    assert [m["you"] for m in shown["members"]] == [False, True]
    await api_b.council_post({"group": gid, "action": "sign", "body": body})
    shown = await api_c.council(gid)
    assert shown["counts"] and not shown["disputed"] and shown["seq"] == 1
    assert shown["full"] == 2 and shown["you"] is None and shown["max_members"] == 16
    assert shown["founding"]["founder"] == keys[0] and shown["founding"]["lasts"]
    assert not shown["founding"]["you"]
    assert (await api_a.council(gid))["founding"]["you"]
    assert (await api_a.council(gid))["you"] == "full member"
    # in people's words (#928): the same sentences in every front end
    assert shown["summary"][0] == "A council of 2: all full members."
    assert [m["name"] for m in shown["members"]] == ["member 1", "member 2"]
    assert shown["founding"]["name"] == "member 1" and shown["keeps"].startswith("A group run")
    assert (await api_a.council(gid))["members"][0]["name"] == "you"

    # acting: the session's checks, in plain words
    with pytest.raises(SessionError, match="founder"):
        await api_b.council_post({"group": gid, "action": "admit", "key": c.identity().key_text})
    with pytest.raises(SessionError, match="not a member"):
        await api_c.council_post({"group": gid, "action": "resign"})
    with pytest.raises(SessionError, match="why"):
        await api_c.council_post({"group": gid, "action": "object",
                                  "key": b.identity().key_text})
    got = await api_a.council_post({"group": gid, "action": "admit",
                                    "key": c.identity().key_text})
    assert got["posted"] and "admit" in got["text"] and got["council"]["counts"]
    got = await api_c.council_post({"group": gid, "action": "object",
                                    "key": b.identity().key_text, "reason": "fordi"})
    assert "Everybody can see it" in got["text"]
    with pytest.raises(SessionError, match="action is one of"):
        await api_a.council_post({"group": gid, "action": "steal"})
    assert (await api_a.council_hearings(gid)) == {"group": gid, "hearings": []}
    # the list of councils: the project's first, then those you know (#928)
    a.subscribe(gid)
    await a.fetch_group(gid)
    listed = (await api_a.councils())["councils"]
    assert [c["project"] for c in listed[:2]] == [True, True]
    assert listed[0]["counts"] is False and listed[0]["keeps"] == "Not on your nodes yet."
    mine = [c for c in listed if c["group"] == gid]
    # the vault keeps the counted manifest: a member may post, others are told why not
    assert isinstance(a.manifest_data(gid).get("council"), dict)
    assert mine and mine[0]["you"] == "full member" and mine[0]["open_hearings"] == 0
    assert (await api_a.council_log(gid)) == {"group": gid, "entries": []}
    assert (await api_a.council_reports(gid)) == {"group": gid, "days": []}
    assert (await api_a.council_candidates(gid)) == {"group": gid, "candidates": [], "members": {}}
    assert (await api_a.council_claims(gid)) == {"group": gid, "claims": []}


async def test_hearings_in_words(net, monkeypatch):
    """A hearing as a person reads it: the change in a sentence, where it stands, who
    objected and why, and whether your key may object yet (UN-RFC 0061, #928)."""
    from datetime import datetime, timedelta, timezone
    a, b, c = net("andreas"), net("bente"), net("carl")
    gid, body = a.council_genesis("dk.raad", "open", [x.identity().key_text for x in (a, b)])
    for x in (a, b):
        await x.council_sign(gid, body)
    closes = datetime.now(timezone.utc) + timedelta(days=3)

    async def hearings(group, now=None):
        return [{"id": "p1", "kind": "manifest", "urgent": False, "reason": "billigere", "seq": 1,
                 "change": {"manifest": {"council": {"sponsors": 1}}}, "state": "open",
                 "objections": 1, "active": 2, "closes": closes, "applies": None,
                 "objectors": [{"key": b.identity().key_text, "reason": "nej", "date": closes,
                                "counts": True}],
                 "you_objected": False}]
    monkeypatch.setattr(c, "council_hearings", hearings)
    monkeypatch.setattr(c, "published_level", lambda name=None: 1)
    (h,) = (await LocalAPI(session=c).council_hearings(gid))["hearings"]
    assert h["text"] == "A newcomer needs 1 sponsor among the full members."
    assert h["state_text"].startswith("Open until") and "2 would extend" in h["state_text"]
    assert (h["extend_at"], h["stop_at"]) == (2, 3)
    assert h["objectors"][0]["name"] == "member 2" and h["objectors"][0]["reason"] == "nej"
    assert not h["can_object"] and "level 1" in h["why_not"]
    monkeypatch.setattr(c, "published_level", lambda name=None: 4)
    (h,) = (await LocalAPI(session=c).council_hearings(gid))["hearings"]
    assert h["can_object"] and h["why_not"] == ""


async def test_a_council_channel_kept_in_the_vault(net):
    """The counted manifest of a council group you know is kept (#928, #930): its members
    may post in its channel (UN-RFC 0054 section 6), others are told why not."""
    a, b, c = net("andreas"), net("bente"), net("carl")
    gid, body = a.council_genesis("dk.kanal", "channel", [x.identity().key_text for x in (a, b)])
    for x in (a, b):
        await x.council_sign(gid, body)
    for x in (a, c):
        x.subscribe(gid)
        await x.council_chain(gid)
        assert isinstance(x.manifest_data(gid).get("council"), dict)
    assert a.write_permission(gid).allowed
    assert not c.write_permission(gid).allowed


def test_the_routes_are_there():
    routes = {(m, p) for m, p, _ in srv.ROUTES}
    assert {("GET", "/api/councils"), ("GET", "/api/council/log"), ("GET", "/api/council/reports"),
            ("GET", "/api/council/candidates"), ("GET", "/api/council/claims")} <= routes
    assert {("GET", "/api/council"), ("POST", "/api/council"),
            ("GET", "/api/council/hearings")} <= routes
