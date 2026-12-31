"""Replicas of a council registrar against one local node, over simulated months
(UN-RFC 0054 sections 8-13 and 20, #690): three members and a shadow decide the same
claims, the shadow is admitted after 60 days of agreeing, a member that signs a
certificate no claim explains is removed, and one that resigns is removed too - each
change one manifest that the replicas computed alike."""

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

import unseenet.client.session as sess
import unseenet.client.session.council as sess_council
import unseenet.client.session.posting as posting
import unseenet.registrar as registrar_mod
import unseenet.replica.run as run_mod
from unseenet import names as nm
from unseenet.client import naming
from unseenet.client.session import Session
from unseenet.core import crypto
from unseenet.core.groups import envelope_tag
from unseenet.core.store import Store
from unseenet.core.vault import Vault
from unseenet.node.server import Node, NodeConfig
from unseenet.replica import rules
from unseenet.replica.run import Replica

KDF = {"ops": 1, "mem": 8192 * 1024}
TLDS = {"com", "dk", "org"}


class Net:
    def __init__(self, addr, tmp, start):
        self.addr, self.tmp = addr, tmp
        self.clock = start
        self.sessions = []

    def session(self, name):
        s = Session(Vault.open(self.tmp / f"{name}.vault", "pw", **KDF), status=lambda *_: None)
        s.new_identity(name, name.title())
        s.add_node(self.addr)
        self.sessions.append(s)
        return s

    def replica(self, s, group, **kw):
        return Replica(s, group, tlds=lambda: TLDS, dns_txt=lambda n: [], now=lambda: self.clock,
                       levels=lambda k: 4, **kw)

    async def found(self, members, founder=None, room=False, groups=False):
        keys = [m.identity().key_text for m in members]
        a = members[0]
        fk = dict(founding_years=1, founder=founder.identity().key_text) if founder else {}
        room_id = None
        if room:
            room_id, body = a.council_genesis("unseenet.names.room", "closed", keys,
                                              date=self.clock, **fk)
            for m in members:
                await m.council_sign(room_id, body)
        claims, body = a.council_genesis("unseenet.names.claims", "open", keys,
                                         fields={"min_pow": 8, "retention_days": 365},
                                         date=self.clock, **fk)
        for m in members:
            await m.council_sign(claims, body)
        fields = {"min_pow": 0, "retention_days": 365, "claims": claims}
        if groups:                                       # UN-RFC 0061 section 3
            for part, kind in (("proposals", "open"), ("talk", "open"), ("log", "channel")):
                g, b = a.council_genesis(f"unseenet.names.{part}", kind, keys,
                                         fields={"min_pow": 8} if kind == "open" else {},
                                         date=self.clock, **fk)
                for m in members:
                    await m.council_sign(g, b)
                fields[part] = g
        group, body = a.council_genesis("unseenet.names", "channel", keys,
                                        fields=fields, date=self.clock, room=room_id, **fk)
        for m in members:
            await m.council_sign(group, body)
        return (group, claims, room_id) if room else (group, claims)


@pytest.fixture
async def net(tmp_path, monkeypatch):
    monkeypatch.setattr(sess, "DEFAULT_POW", 8)
    from unseenet.node import server as node_server
    monkeypatch.setattr(node_server, "POST_PAST", timedelta(days=3650))
    # months pass on the test's clock, not the node's: it keeps what is old to it
    monkeypatch.setattr(Node, "_keep_old", lambda self, art, manifest: True)
    node = Node(Store(), NodeConfig(min_pow=6, forward_delay=(0, 0)))
    server = await node.serve("127.0.0.1", 0)
    start = (datetime.now(timezone.utc) - timedelta(days=110)).replace(
        hour=0, minute=30, second=0, microsecond=0)
    w = Net(f"127.0.0.1:{server.sockets[0].getsockname()[1]}", tmp_path, start)
    for mod in (posting, registrar_mod, run_mod, sess_council):
        real = mod.new_article
        monkeypatch.setattr(mod, "new_article",
                            lambda *a, _real=real, **k: _real(*a, **{**k, "now": k.get("now") or w.clock}))
    yield w
    for s in w.sessions:
        await s.close()
    server.close()


async def claim(net, user, name, replicas=()):
    """A whole public claim: commit now, reveal an hour and a half later. The replicas
    run in between, as they do every few minutes: a commit seen more than an hour
    after its Date is late (UN-RFC 0054 section 8)."""
    await naming.claim(user, name)
    net.clock += timedelta(minutes=10)
    for r in replicas:
        await r.run_once()
    net.clock -= timedelta(minutes=10)
    c = naming._store(user)["commits"][-1]
    c["date"] = nm.rfc3339(net.clock.replace(minute=net.clock.minute // 10 * 10, second=0,
                                             microsecond=0))
    net.clock += timedelta(minutes=90)
    assert await naming.reveal_due(user, now=net.clock) == [name]


async def test_replicas_agree_admit_a_shadow_and_remove_a_member(net, monkeypatch):
    a, b, c = net.session("a"), net.session("b"), net.session("c")
    group, claims = await net.found([a, b, c])
    monkeypatch.setattr(nm, "NAMES_GROUP", group)
    shadow = net.session("shadow")
    user = net.session("user")
    reps = [net.replica(s, group) for s in (a, b, c)]
    sh = net.replica(shadow, group)
    await user.refresh_naming()
    assert naming.claims_are_public(user)

    names = iter(["lorensen", "andlo", "marsvin", "sonia", "jaxie", "regin", "bente", "ole"])
    admitted = None
    for day in range(80):
        if day % 10 == 1:                          # a claim now and then
            await claim(net, user, next(names), (*reps, sh))
        net.clock = net.clock.replace(hour=21)     # past every report's random time
        for r in (*reps, sh):
            await r.run_once()
        chain = await a.council_chain(group)
        if admitted is None and chain.current.member(shadow.identity().public_key):
            admitted = rules.day_of(net.clock)
            break
        net.clock = net.clock.replace(minute=30) + timedelta(hours=4)    # the next day

    # every member decided every claim alike, and issued one certificate each
    certs = [rules.Cert(nm.parse_certificate(m.body), m.date)
             for m in await user.fetch_group(group) if m.subject.startswith("name ")]
    by = {}
    for x in certs:
        by.setdefault(x.cert.decision, set()).add(x.cert.registrar)
    assert len(by) == 3                    # a key holds at most 3 names: the rest refused
    assert all(v == {s.identity().key_text for s in (a, b, c)} for v in by.values())
    await user.refresh_naming()
    assert {x.name for x in naming.my_names(user)} == {"lorensen", "andlo", "marsvin"}
    # ... and every replica made the same decisions, refusals included (section 10)
    hashes = [[d[2] for d in r.reg.st["decisions"]] for r in (*reps, sh)]
    assert len(hashes[0]) == 7 and all(h == hashes[0] for h in hashes)
    # ... and a person reads the claims in sentences (#928): newest first, given or not
    shown = await user.council_claims(group, days=100, now=net.clock)
    assert [c["name"] for c in shown][::-1] == ["lorensen", "andlo", "marsvin", "sonia", "jaxie",
                                                "regin", "bente", "ole"][:len(shown)]
    given = {c["name"]: c for c in shown if c["state"] == "given"}
    assert set(given) == {"lorensen", "andlo", "marsvin"}
    assert given["andlo"]["text"].startswith("The name andlo was given to ")
    assert {c["state"] for c in shown} - {"given"} <= {"answered", "waiting"}

    # the shadow's reports agreed with the council, and it was admitted on probation
    assert admitted is not None
    cur = (await a.council_chain(group)).current
    m = cur.member(shadow.identity().public_key)
    assert cur.seq == 2 and not m.full and m.by is None
    # 60 settled days, all known to the members: on the 68th day after the genesis
    assert m.joined == admitted == rules.day_of(net.clock)
    assert (admitted - cur.members[0].joined).days == 68
    # ... in the claims group too (section 8)
    for r in reps:
        await r.run_once()
    assert (await a.council_chain(claims)).current.member(shadow.identity().public_key)

    # a member signs a certificate no claim explains: the others remove it
    forged = nm.make_certificate(c.identity(), "microsoft", user.identity().key_text, 1,
                                 claim="<nothing@x>", claimed=net.clock)
    await reps[2].reg._post_json("name microsoft", forged.to_json() + "\n")
    posted = rules.day_of(net.clock)
    # judged once its commit would surely have been seen: 8 days and an hour on
    net.clock += timedelta(days=1)
    for r in reps[:2]:
        await r.run_once()
    assert reps[0].status.get("next_change") is None
    net.clock += timedelta(days=8)
    for r in reps:
        await r.run_once()
    cur = (await a.council_chain(group)).current
    assert cur.member(c.identity().public_key) is None and cur.seq == 3
    assert cur.date == posted                       # the day of the certificate itself
    assert reps[0].status["role"] == "full member"
    assert sh.role(cur) == "member on probation"

    # a member resigns (section 20); the remaining full members remove it - but not
    # below 2 full members, so here the change would not count and nothing happens
    await reps[1].reg._post_json(rules.RESIGN, "{}\n")
    net.clock += timedelta(days=1)
    for r in reps[:2]:
        await r.run_once()
    assert (await a.council_chain(group)).current.seq == 3


async def test_holding_and_agreeing(net, monkeypatch, tmp_path):
    """Section 13: an operator who holds removals sees the change and lets it go."""
    from unseenet.replica import cli
    a, b, c = net.session("a"), net.session("b"), net.session("c")
    group, _ = await net.found([a, b, c])
    monkeypatch.setattr(nm, "NAMES_GROUP", group)
    dirs = [tmp_path / n for n in "abc"]
    for d in dirs:
        d.mkdir()
        cli.write_config(d, {"group": group, "hold": ["removal"]})
    reps = [net.replica(s, group, state_dir=d, config=lambda d=d: cli.read_config(d))
            for s, d in zip((a, b, c), dirs)]
    for r in reps:
        await r.run_once()
    forged = nm.make_certificate(c.identity(), "microsoft", a.identity().key_text, 1,
                                 claim="<nothing@x>", claimed=net.clock)
    await reps[2].reg._post_json("name microsoft", forged.to_json() + "\n")
    posted = rules.day_of(net.clock)
    # judged once its commit would surely have been seen: 8 days and an hour on
    net.clock += timedelta(days=1)
    for r in reps[:2]:
        await r.run_once()
    assert reps[0].status.get("next_change") is None
    net.clock += timedelta(days=8)
    for r in reps[:2]:
        await r.run_once()
    assert (await a.council_chain(group)).current.seq == 1         # held by both
    held = reps[0].status["held"]
    (label,) = held
    assert label == f"removal:{c.identity().key_text}"
    text = "\n".join(cli.explain(cli.read_status(dirs[0]), cli.read_config(dirs[0])))
    assert "HELD, waiting for you" in text and f"unseenet-replica agree {label}" in text
    assert "FULL MEMBER" in text

    # both operators agree
    for d in dirs[:2]:
        args = type("A", (), {"dir": str(d), "label": label, "force": False})()
        assert cli.agree(args) == 0
    for r in reps[:2]:
        await r.run_once()
    cur = (await a.council_chain(group)).current
    assert cur.seq == 2 and cur.member(c.identity().public_key) is None


def test_status_in_plain_words():
    from unseenet.replica import cli
    now = datetime(2026, 11, 1, 12, tzinfo=timezone.utc)
    st = {"role": "shadow", "group": "unseenet.names@x", "key": "ed25519:k", "level": 2,
          "min_level": 4, "reports_60": 12, "members": 3, "full": 3,
          "time": "2026-11-01T11:55:00Z", "software": "unseenet-replica 0.7.0"}
    text = "\n".join(cli.explain(st, {}, now))
    assert "SHADOW" in text and "12 (55 are needed)" in text and "level 2 of the 4" in text
    assert "5 minutes ago" in text
    st["time"] = "2026-11-01T09:00:00Z"
    assert "is it running?" in "\n".join(cli.explain(st, {}, now))
    assert "has not finished a round" in cli.explain({}, {}, now)[0]


async def test_the_founder_admits_a_shadow_faster(net, monkeypatch):
    """Section 19: the founder - not a member - asks; the replicas admit the shadow once it
    has reported for 7 settled days, and promote it after 30 days. Then the founder
    renounces, and the replicas post that too."""
    a, b, founder = net.session("a"), net.session("b"), net.session("project")
    group, claims = await net.found([a, b], founder=founder)
    monkeypatch.setattr(nm, "NAMES_GROUP", group)
    shadow = net.session("shadow")
    reps = [net.replica(s, group) for s in (a, b)]
    sh = net.replica(shadow, group)
    from unseenet.client.session import SessionError
    with pytest.raises(SessionError, match="only the council's founder"):
        await a.council_act(group, "admit", shadow.identity().key_text)
    await founder.council_act(group, "admit", shadow.identity().key_text)
    outsider = net.session("outsider")
    await outsider.council_act(group, "object", shadow.identity().key_text, "Ukendt operatør")
    start = rules.day_of(net.clock)
    for day in range(60):
        net.clock = net.clock.replace(hour=21)
        for r in (*reps, sh):
            await r.run_once()
        if day == 10:                 # a candidate as a person sees it (#928, section 13.1)
            (c,) = (await a.council_candidates(group, now=net.clock))["candidates"]
            assert c["key"] == shadow.identity().key_text and c["founder_asked"]
            assert 1 <= c["reported"] <= 10 and (c["window"], c["need"]) == (60, 55)
            assert [o["reason"] for o in c["objections"]] == ["Ukendt operatør"]
            assert "The founder asked to admit it" in " ".join(c["text"])
        m = (await a.council_chain(group)).current.member(shadow.identity().public_key)
        if m is not None and m.full:
            break
        net.clock = net.clock.replace(minute=30) + timedelta(hours=4)
    cur = (await a.council_chain(group)).current
    m = cur.member(shadow.identity().public_key)
    assert m.by == "founder" and m.full
    assert (m.joined - start).days == 15                 # 7 settled days: days 0-6, by day 15
    assert (rules.day_of(net.clock) - m.joined).days == 30
    for r in reps:                    # the claims group follows at the next round (section 8)
        await r.run_once()
    assert (await a.council_chain(claims)).current.member(shadow.identity().public_key).full

    await founder.council_act(group, "renounce")
    net.clock += timedelta(days=1)
    for r in (*reps, sh):
        await r.run_once()
    for r in (*reps, sh):                                 # three full members: 2 of 3 count
        await r.run_once()
    assert (await a.council_chain(group)).current.founding.renounced
    with pytest.raises(SessionError, match="renounced"):
        await founder.council_act(group, "admit", a.identity().key_text)


def test_setup_without_systemd(tmp_path, monkeypatch, capsys):
    """``unseenet-replica setup --no-systemd``: key, vault, passphrase and config in one
    folder; ``status`` before the first round says what to expect."""
    import json as _json
    import shutil
    from unseenet.replica import cli
    monkeypatch.setenv("UNSEENET_INSECURE_FAST_KDF", "1")
    real = shutil.which
    monkeypatch.setattr(shutil, "which", lambda n: "/usr/bin/tor" if n == "tor" else real(n))
    d = tmp_path / "replica"
    assert cli.main(["--dir", str(d), "setup", "--no-systemd", "--hold", "removal",
                     "--group", "unseenet.names@abcdefghijklmnop"]) == 0
    out = capsys.readouterr().out
    assert "SHADOW" in out and "ed25519:" in out
    assert (d / "replica.vault").exists() and (d / "passphrase").exists()
    if os.name == "posix":                         # only the owner reads it
        assert (d / "passphrase").stat().st_mode & 0o077 == 0
    cfg = _json.loads((d / "config.json").read_text())
    assert cfg["hold"] == ["removal"] and cfg["group"] == "unseenet.names@abcdefghijklmnop"
    assert cli.main(["--dir", str(d), "setup", "--no-systemd"]) == 1        # not twice
    capsys.readouterr()
    assert cli.main(["--dir", str(d), "status"]) == 0
    assert "has not finished a round" in capsys.readouterr().out
    assert cli.main(["--dir", str(d), "hold", "all"]) == 0
    assert _json.loads((d / "config.json").read_text())["hold"] == ["admission", "promotion", "proposal", "removal"]
    with pytest.raises(SystemExit):
        cli.main(["--dir", str(d), "hold", "everything"])



def test_setup_with_the_operators_passphrase(tmp_path, monkeypatch, capsys):
    """In a container the passphrase is a secret the operator keeps: ``setup
    --passphrase-file`` locks the vault with it and writes no passphrase of its own."""
    import shutil
    from unseenet.core.vault import Vault
    from unseenet.replica import cli
    monkeypatch.setenv("UNSEENET_INSECURE_FAST_KDF", "1")
    real = shutil.which
    monkeypatch.setattr(shutil, "which", lambda n: "/usr/bin/tor" if n == "tor" else real(n))
    secret = tmp_path / "secret"
    secret.write_text("short\n")
    d = tmp_path / "replica"
    assert cli.main(["--dir", str(d), "setup", "--no-systemd", "--passphrase-file", str(secret)]) == 1
    secret.write_text("a long passphrase only I know\n")
    assert cli.main(["--dir", str(d), "setup", "--no-systemd", "--passphrase-file", str(secret)]) == 0
    assert "Start it:" not in capsys.readouterr().out
    assert not (d / "passphrase").exists()
    Vault.open(d / "replica.vault", "a long passphrase only I know").close()

# --- the council's room (UN-RFC 0054 section 21, #819): its key is handed on by the
# replicas themselves - a first epoch for the founding members, a grant to each
# newcomer, and a new epoch without anybody who left - and nodes take only full
# members' keys, the first one for each epoch.

async def rounds(reps, n=1):
    for _ in range(n):
        for r in reps:
            await r.run_once()


async def readable(s, room):
    return [m.body.strip() for m in await s.fetch_group(room) if m.readable and m.body.strip()]


async def test_the_replicas_hand_on_the_rooms_key(net, monkeypatch):
    a, b, c, founder = (net.session(n) for n in ("a", "b", "c", "project"))
    group, claims, room = await net.found([a, b, c], founder=founder, room=True)
    monkeypatch.setattr(nm, "NAMES_GROUP", group)
    reps = [net.replica(s, group) for s in (a, b, c)]
    first = min((a, b, c), key=lambda s: s.identity().key_text)

    # the first epoch: the full member whose key sorts first issues it, at once; the
    # others take their key at their next round
    await rounds(reps, 2)
    keys = await a.council_room_keys(room)
    assert [(k["kind"], k["epoch"], k["author"]) for k in keys] == [
        ("key-update", 1, first.identity().key_text)]
    # every member can read what another writes there
    await b.post(room, "Hej", "Kun for rådet\n")
    assert "Kun for rådet" in await readable(c, room)
    assert "Kun for rådet" in await readable(a, room)

    # nodes take keys only from full members, and one key update per epoch
    from unseenet.client.session import SessionError
    stranger = net.session("stranger")
    with pytest.raises(SessionError):
        await stranger.council_room_issue(room, 2, [stranger.identity().public_key])
    with pytest.raises(SessionError, match="set already"):
        await b.council_room_issue(room, 1, [b.identity().public_key])

    # a newcomer gets the key by a grant (the founder's way in, section 19)
    shadow = net.session("shadow")
    sh = net.replica(shadow, group)
    await founder.council_act(group, "admit", shadow.identity().key_text)
    for _ in range(20):
        net.clock = net.clock.replace(hour=21)
        await rounds([*reps, sh])
        if (await a.council_chain(group)).current.member(shadow.identity().public_key):
            break
        net.clock = net.clock.replace(minute=30) + timedelta(hours=4)
    await rounds(reps, 2)                       # the room in step, then the grant
    keys = await a.council_room_keys(room)
    assert keys[-1]["kind"] == "key-grant" and keys[-1]["epoch"] == 1
    assert envelope_tag(room, 1, shadow.identity().public_key) in keys[-1]["tags"]
    assert "Kun for rådet" in await readable(shadow, room)

    # a member leaves: a new epoch without it, closing the one before
    forged = nm.make_certificate(c.identity(), "microsoft", a.identity().key_text, 1,
                                 claim="<nothing@x>", claimed=net.clock)
    await reps[2].reg._post_json("name microsoft", forged.to_json() + "\n")
    net.clock += timedelta(days=9)
    await rounds([reps[0], reps[1], sh], 3)
    cur = (await a.council_chain(group)).current
    assert cur.member(c.identity().public_key) is None
    keys = await a.council_room_keys(room)
    new = [k for k in keys if k["kind"] == "key-update" and k["epoch"] == 2]
    assert len(new) == 1 and new[0]["closes"]
    assert envelope_tag(room, 2, c.identity().public_key) not in new[0]["tags"]
    assert envelope_tag(room, 2, shadow.identity().public_key) in new[0]["tags"]
    await a.fetch_group(room)
    await a.post(room, "Ny nøgle", "Efter Carl\n")
    assert "Efter Carl" in await readable(shadow, room)
    assert "Efter Carl" not in await readable(c, room)


# --- proposals, hearings and the log (UN-RFC 0061, #820) ---------------------------------------

async def test_a_proposal_with_a_hearing(net, monkeypatch, tmp_path):
    """Members propose and second through the outbox, the hearing opens in the log,
    ripened keys object, and a passed proposal is applied by the replicas themselves;
    one with more objections than active members fails."""
    from unseenet.replica import cli
    a, b, c = net.session("a"), net.session("b"), net.session("c")
    group, claims = await net.found([a, b, c], groups=True)
    monkeypatch.setattr(nm, "NAMES_GROUP", group)
    dirs = {s: tmp_path / s.identity().key_text[8:16] for s in (a, b, c)}
    for d in dirs.values():
        d.mkdir()
    reps = [net.replica(s, group, state_dir=dirs[s], config=lambda d=dirs[s]: cli.read_config(d))
            for s in (a, b, c)]
    for r in reps:
        await r.run_once()
    cur = (await a.council_chain(group)).current
    logbook = cur.data["log"]

    # b speaks in the talk group (active); a proposes, b seconds; c is silent (not active)
    assert cli.main(["--dir", str(dirs[b]), "talk", "Hej", "Jeg er her"]) == 0
    for r in reps:
        await r.run_once()
    assert cli.main(["--dir", str(dirs[a]), "propose", "--set", "min_level=3",
                     "--reason", "Billigere nøgler"]) == 0
    await reps[0].run_once()
    net.clock += timedelta(hours=2)
    for r in reps:
        await r.run_once()
    (pid,) = cli.read_status(dirs[b])["proposals_pending"]
    assert cli.main(["--dir", str(dirs[b]), "second", pid, "--yes"]) == 0
    for r in reps:
        await r.run_once()
    (h,) = await a.council_hearings(group, now=net.clock)
    assert h["id"] == pid and h["state"] == "open" and h["active"] == 2
    assert f"hearing {pid} open" in {m.subject for m in await a.fetch_group(logbook)}

    # one ripened outsider objects: O = 1 is not more than F / 2 = 1 - it passes
    outsider = net.session("outsider")
    await outsider.council_act(group, "object", pid, "Nej tak")
    (h,) = await a.council_hearings(group, now=net.clock)
    # who and why (#928); this client has no ripening header for it, so it does not count
    assert [(o["key"], o["reason"], o["counts"]) for o in h["objectors"]] == \
        [(outsider.identity().key_text, "Nej tak", False)]
    assert not h["you_objected"]
    net.clock += timedelta(days=15, hours=1)
    for r in reps:
        await r.run_once()
    cur = (await a.council_chain(group)).current
    assert cur.seq == 2 and cur.min_level == 3
    subjects = {m.subject for m in await a.fetch_group(logbook)}
    assert {f"hearing {pid} closed", "council 2"} <= subjects
    assert "passed" in next(m.body for m in await a.fetch_group(logbook)
                            if m.subject == f"hearing {pid} closed")
    # the log as a person reads it (#928): each entry once, in a sentence, by whom
    entries = {e["subject"]: e for e in await a.council_log(group)}
    closed = entries[f"hearing {pid} closed"]
    assert closed["text"] == ("A proposal passed with 1 objection: Keys must be ripened to "
                              "level 3 to join the council or object.")
    assert len(closed["by"]) == 3 and closed["by_names"][0] in ("you", "member 2", "member 3")
    assert entries["council 2"]["text"] == \
        "Now in force: Keys must be ripened to level 3 to join the council or object."

    # a second proposal meets three objections: more than the 2 active members - it fails.
    # It is made from the council as it is now (manifest 2): one made from an older
    # manifest would never count (UN-RFC 0061 section 4)
    for r in reps:
        await r.run_once()
    assert cli.read_status(dirs[a])["seq"] == 2
    assert cli.main(["--dir", str(dirs[a]), "propose", "--set", "title=Navne",
                     "--reason", "Et navn"]) == 0
    for r in reps:
        await r.run_once()
    (pid2,) = cli.read_status(dirs[b])["proposals_pending"]
    assert cli.main(["--dir", str(dirs[b]), "second", pid2, "--yes"]) == 0
    for r in reps:
        await r.run_once()
    for n in range(3):
        await net.session(f"o{n}").council_act(group, "object", pid2, "Nej")
    net.clock += timedelta(days=15, hours=1)
    for r in reps:
        await r.run_once()
    assert (await a.council_chain(group)).current.seq == 2
    closed = next(m.body for m in await a.fetch_group(logbook) if m.subject == f"hearing {pid2} closed")
    assert "failed" in closed and "3 objections" in closed


async def test_two_passed_proposals_one_manifest_each(net, monkeypatch, tmp_path):
    """Two proposals that pass on the same day are applied one after the other, each in
    its own manifest, never as two manifests with one number (UN-RFC 0061 section 4)."""
    from unseenet.replica import cli
    a, b, c = net.session("a"), net.session("b"), net.session("c")
    group, _ = await net.found([a, b, c], groups=True)
    monkeypatch.setattr(nm, "NAMES_GROUP", group)
    dirs = {s: tmp_path / s.identity().key_text[8:16] for s in (a, b, c)}
    for d in dirs.values():
        d.mkdir()
    reps = [net.replica(s, group, state_dir=dirs[s], config=lambda d=dirs[s]: cli.read_config(d))
            for s in (a, b, c)]
    for r in reps:
        await r.run_once()
    assert cli.main(["--dir", str(dirs[b]), "talk", "Hej", "Jeg er her"]) == 0
    for change in (["min_level=3"], ["title=Navne"]):
        assert cli.main(["--dir", str(dirs[a]), "propose", "--set", *change,
                         "--reason", "To ting"]) == 0
    for r in reps:
        await r.run_once()
    pending = cli.read_status(dirs[b])["proposals_pending"]
    assert len(pending) == 2
    for pid in pending:
        assert cli.main(["--dir", str(dirs[b]), "second", pid, "--yes"]) == 0
    for r in reps:
        await r.run_once()
    assert len(await a.council_hearings(group, now=net.clock)) == 2
    net.clock += timedelta(days=15, hours=1)
    for _ in range(3):
        for r in reps:
            await r.run_once()
    chain = await a.council_chain(group)
    assert not chain.disputed
    assert chain.current.seq == 3
    assert chain.current.min_level == 3 and chain.current.data["title"] == "Navne"


async def test_a_copy_of_a_replica_stops_signing(net, monkeypatch, tmp_path):
    """UN-RFC 0054 section 7: two replicas with one key could split the council. The one
    that finds a post with its key that it did not send stops, until the operator says
    the other is gone."""
    import shutil
    from unseenet.replica import cli
    a, b, c = net.session("a"), net.session("b"), net.session("c")
    group, _ = await net.found([a, b, c])
    monkeypatch.setattr(nm, "NAMES_GROUP", group)
    a.save()
    shutil.copy(net.tmp / "a.vault", net.tmp / "a-copy.vault")      # the old machine, still running
    copy = Session(Vault.open(net.tmp / "a-copy.vault", "pw", **KDF), status=lambda *_: None)
    d1, d2 = tmp_path / "one", tmp_path / "two"
    d1.mkdir(), d2.mkdir()
    one = net.replica(a, group, state_dir=d1, config=lambda: cli.read_config(d1))
    two = net.replica(copy, group, state_dir=d2, config=lambda: cli.read_config(d2))
    st = await one.run_once()                     # posts its heartbeat
    assert "twin" not in st
    st = await two.run_once()
    assert st["twin"]["subject"].startswith(rules.ALIVE)
    assert "STOPPED" in "\n".join(cli.explain(cli.read_status(d2), {}))
    signed = list(copy.data["replica"]["mine"])
    net.clock += timedelta(hours=1)
    assert (await two.run_once())["twin"]                          # still stopped
    assert list(copy.data["replica"]["mine"]) == signed            # and sent nothing
    assert "twin" not in await one.run_once()                     # the other sent nothing
    assert cli.main(["--dir", str(d2), "twin-gone"]) == 0
    net.clock += timedelta(hours=1)
    assert "twin" not in await two.run_once()


def test_dir_before_or_after_the_command(tmp_path, capsys):
    """The service units name the folder; both places work (the units of before wrote
    ``run --dir ...``, which argparse refused, so the service never started)."""
    from unseenet.replica import cli
    assert cli.main(["--dir", str(tmp_path), "status"]) == 1
    assert cli.main(["status", "--dir", str(tmp_path)]) == 1
    assert str(tmp_path) in capsys.readouterr().out
    assert "--dir {dir} run " in cli.SERVICE_UNIT and "--dir {dir} update" in cli.UPDATE_UNIT


def test_the_main_channel_follows_the_commit(tmp_path, monkeypatch):
    """main keeps the last release's version number, so the commit tells whether there
    is anything new (pip --upgrade alone never updated a replica on main)."""
    from types import SimpleNamespace

    from unseenet.replica import cli
    ran = []

    def fake(cmd, check=True):
        ran.append(cmd)
        if cmd[0] == "git":
            return SimpleNamespace(returncode=0, stdout=f"{'a' * 40}\trefs/heads/main\n", stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(cli, "_run", fake)
    assert cli._update_main(tmp_path) == 0
    assert any("--force-reinstall" in c for c in ran) and ["systemctl", "restart", cli.SERVICE] in ran
    ran.clear()
    assert cli._update_main(tmp_path) == 0
    assert [c[0] for c in ran] == ["git"]                  # nothing new: nothing installed


async def test_the_registrar_moves_to_its_council(net, monkeypatch, tmp_path):
    """UN-RFC 0054 section 14 (#691): the founding replicas sign the genesis from a draft
    through their outbox, re-issue the old group's certificates valid at the genesis, and
    clients follow the old group's last manifest (``moved_to``) to the council - keeping
    the old certificates issued before the move."""
    from unseenet import known_nodes as kn
    from unseenet.core.groups import manifest_article
    from unseenet.replica import cli
    proj, a, b, c, user = (net.session(n) for n in ("proj", "a", "b", "c", "user"))
    monkeypatch.setattr(kn, "PROJECT_KEY", proj.identity().key_text)
    old = await proj.create_group("unseenet.names", "channel", min_pow=8,
                                  posters=[proj.identity().key_text])
    monkeypatch.setattr(nm, "NAMES_GROUP", old)
    alice = crypto.Identity.generate().key_text
    cert = nm.make_certificate(proj.identity(), "alice", alice, 1, net.clock - timedelta(days=30))
    await proj.post(old, nm.certificate_subject("alice"), cert.to_json() + "\n",
                    content_type="application/json")
    net.clock += timedelta(days=1)
    # the draft, made by somebody who is not a member; the founder is another key
    keys = [m.identity().key_text for m in (a, b, c)]
    claims, cbody = user.council_genesis("unseenet.names.claims", "open", keys,
                                         fields={"min_pow": 8}, date=net.clock,
                                         founding_years=3, founder=user.identity().key_text)
    group, body = user.council_genesis("unseenet.names", "channel", keys,
                                       fields={"min_pow": 0, "claims": claims}, date=net.clock,
                                       founding_years=3, founder=user.identity().key_text)
    draft = tmp_path / "genesis.council.json"
    draft.write_text(__import__("json").dumps(
        {"v": 1, "group": group, "body": body, "also": [{"group": claims, "body": cbody}]}))
    reps = []
    for s in (a, b, c):
        d = tmp_path / s.identity().key_text[8:16]
        d.mkdir()
        cli.write_config(d, {"group": old, "hold": [], "agreed": []})
        (d / "status.json").write_text(__import__("json").dumps({"key": s.identity().key_text}))
        assert cli.main(["--dir", str(d), "sign", str(draft), "--yes"]) == 0
        assert cli.read_config(d)["group"] == group and cli.read_config(d)["moved_from"] == old
        reps.append(net.replica(s, group, state_dir=d))
    await rounds(reps, 3)            # sign, re-issue, then read each other's re-issues
    assert all(r.status.get("role") == "full member" for r in reps)
    assert all(r.status.get("disputed") is False for r in reps)
    reissued = [x for x in reps[0].reg.certs if x.name == "alice"]
    assert {x.registrar for x in reissued} == set(keys)          # each member re-issued it
    assert all((x.key, x.serial, x.issued, x.expires) == (cert.key, 1, cert.issued, cert.expires)
               for x in reissued)
    # a certificate the old registrar issues after the move does not count
    late = nm.make_certificate(proj.identity(), "bob", alice, 1, net.clock + timedelta(hours=2))
    data = proj.manifest_data(old)
    data.update({"serial": int(data["serial"]) + 1, nm.MOVED_TO: group,
                 nm.MOVED_ON: nm.rfc3339(net.clock + timedelta(hours=1))})
    data.pop("claims", None)
    await proj.post_article(manifest_article(proj.identity(), old, data, pow_bits=8))
    net.clock += timedelta(hours=3)
    await proj.post(old, nm.certificate_subject("bob"), late.to_json() + "\n",
                    content_type="application/json")
    st = naming._store(user)
    await naming._read_names(user, st)
    names = st["names"]
    assert names["public"] and names["claims"] == claims
    assert set(keys) <= set(names["registrars"])
    got = {nm.parse_certificate(t).name for t in names["certs"]}
    assert "alice" in got and "bob" not in got


async def test_a_replica_reads_the_councils_groups_wide(net, monkeypatch):
    """#840: the registrar group, the claims group and the room are read through several
    nodes (here, the one there is: the status says so)."""
    a, b = net.session("a"), net.session("b")
    group, claims, room = await net.found([a, b], room=True)
    monkeypatch.setattr(nm, "NAMES_GROUP", group)
    r = net.replica(a, group)
    st = await r.run_once()
    assert set(a._wide_groups()) >= {group, claims, room}
    assert a._wide_groups()[claims] == run_mod.READ_THROUGH
    assert st["read_through"]["registrar"] == [net.addr]
    assert "withheld" not in st
    r.config = lambda: {"read_through": 3}
    await r.run_once()
    assert a._wide_groups()[group] == 3


async def test_a_round_notes_members_candidates_and_posts(net, monkeypatch):
    """#874: what `unseenet-replica members`, `hearings` and `read` show comes from the
    round's status - public things only."""
    a, b = net.session("a"), net.session("b")
    group, claims = await net.found([a, b], groups=True)
    monkeypatch.setattr(nm, "NAMES_GROUP", group)
    chain = await a.council_chain(group)
    await a.post(chain.current.data["talk"], "Hej rådet", "Første ord\n")
    st = await net.replica(a, group).run_once()
    assert [m["you"] for m in st["council_members"]] == [True, False]
    assert all(m["full"] for m in st["council_members"]) and st["candidates"] == []
    assert st["claims"] == claims
    assert [p["subject"] for p in st["posts"]["talk"]] == ["Hej rådet"]
    assert st["posts"]["talk"][0]["author"] == a.identity().key_text


def test_the_member_commands(tmp_path, capsys):
    from unseenet.replica import cli as rc
    key = crypto.Identity.generate().key_text
    st = {"role": "full member", "group": "g@x", "seq": 3, "claims": "c@x",
          "groups": {"proposals": "p@x", "talk": "t@x", "log": "l@x"},
          "council_members": [{"key": key, "full": True, "joined": "2026-10-01T00:00:00Z",
                               "by": None, "you": True, "last_post": None, "objections": 0}],
          "candidates": [{"key": key, "you": False, "level": 3, "reports_60": 12,
                          "agreeing_60": 12, "sponsors": [key], "admitted_by_founder": False,
                          "objections": 1}],
          "hearings": [{"id": "abcd", "kind": "manifest", "reason": "fordi", "state": "open",
                        "objections": 0, "active": 2, "closes": "2026-11-20T00:00:00Z",
                        "urgent": False}],
          "posts": {"talk": [{"id": "<1@x>", "subject": "Hej", "author": key,
                              "date": "2026-11-02T10:00:00Z", "text": "Første ord\n"}], "log": []}}
    (tmp_path / "status.json").write_text(json.dumps(st))
    (tmp_path / "config.json").write_text("{}")
    d = ["--dir", str(tmp_path)]
    assert rc.main(d + ["members"]) == 0
    out = capsys.readouterr().out
    assert "(you)" in out and "reports 12/60 days" in out and "sponsored by 1" in out
    assert rc.main(d + ["hearings"]) == 0 and "abcd  open" in capsys.readouterr().out
    assert rc.main(d + ["read", "talk"]) == 0 and "Første ord" in capsys.readouterr().out
    assert rc.main(d + ["reply", "<1@x>", "Svar"]) == 0
    assert rc.main(d + ["sponsor", key, "--yes"]) == 0
    assert rc.main(d + ["unsponsor", key]) == 0
    queued = [json.loads(p.read_text()) for p in sorted((tmp_path / "outbox").glob("*.json"))]
    assert [q["subject"] for q in queued] == ["Re: Hej", f"sponsor {key}", f"unsponsor {key}"]
    assert queued[0]["references"] == ["<1@x>"] and queued[1]["group"] == "c@x"
    with pytest.raises(SystemExit):
        rc.main(d + ["reply", "<none@x>", "Svar"])
    st["role"] = "member on probation"
    (tmp_path / "status.json").write_text(json.dumps(st))
    with pytest.raises(SystemExit, match="full members"):
        rc.main(d + ["sponsor", key, "--yes"])


def test_a_proposal_that_would_undo_another_is_refused(tmp_path, monkeypatch):
    """A passed manifest change replaces each field whole: a second open proposal that
    sets the same field would undo the first, so ``propose`` refuses it (#924)."""
    import json as _json
    from types import SimpleNamespace

    from unseenet.core import proposals as pr
    from unseenet.replica import cli as rcli
    root = {"manifest": {"fields": {"lists": {"nodes": "a@b", "root": "c@d"}}}}
    assert pr.touched(root) == {"lists"}
    assert pr.touched({"manifest": {"council": {"min_level": 4}}}) == {"min_level"}
    assert pr.touched({"list": {"root": {}}}) == set()
    st = {"hearings": [{"id": "p1", "state": "open", "fields": ["imports", "lists"],
                        "applied": False},
                       {"id": "p0", "state": "passed", "fields": ["lists"], "applied": True},
                       {"id": "p9", "state": "failed", "fields": ["lists"], "applied": True}],
          "proposals_pending": {}}
    sources = {"manifest": {"fields": {"lists": {"nodes": "a@b", "sources": "e@f"}}}}
    assert rcli._overlapping(st, sources) == ["proposal p1 (open) sets lists too"]
    assert rcli._overlapping(st, {"manifest": {"fields": {"announce": {}}}}) == []

    monkeypatch.setattr(rcli, "_groups", lambda d, lists=False: (
        {**st, "group": "unseenet.lists@" + "a" * 16, "seq": 3}, {"proposals": "x@y"}))
    queued = []
    monkeypatch.setattr(rcli, "_queue", lambda d, item: queued.append(item))
    f = tmp_path / "change.json"
    f.write_text(_json.dumps(sources))
    args = SimpleNamespace(dir=str(tmp_path), lists=True, change_file=str(f), reason="r",
                           days=None, urgent=False, anyway=False)
    with pytest.raises(SystemExit, match="p1 .open. sets lists"):
        rcli.propose(args)
    assert not queued
    args.anyway = True
    assert rcli.propose(args) == 0 and len(queued) == 1
