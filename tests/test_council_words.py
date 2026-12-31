"""#928 part 2: a council, its proposals and hearings in people's words, made in the core
so that every front end says the same."""

from datetime import datetime, timedelta, timezone

from unseenet.core import council as cn
from unseenet.core import council_words as cw
from unseenet.core import crypto

G = datetime(2026, 11, 2, 12, 20, tzinfo=timezone.utc)

# the project's list council's own proposals (unseenet.lists, Nov-Dec 2026)
LISTS = {"nodes": "unseenet.nodes@gjv472lkhc375x4h"}
ROOT = {"manifest": {"fields": {"imports": {"root": "sha256:2a94"},
                                "lists": {**LISTS, "root": "unseenet.hierarchies@mgfepu2oyno57n7l"}}}}
GATEWAYS = {"manifest": {"fields": {"announce": {"gateways": "unseenet.gateways@fzfnyoi7woukrk4k"}}}}


def test_a_change_in_a_sentence():
    assert cw.change_text(ROOT, {"lists": LISTS}) == \
        "The council takes on the root list (the top-level hierarchies)."
    assert cw.change_text(GATEWAYS, {"lists": LISTS}).startswith(
        "The council keeps the gateway directory")
    assert cw.change_text({"manifest": {"council": {"min_level": 3, "sponsors": 0}}}) == (
        "Keys must be ripened to level 3 to join the council or object. "
        "Anybody may join without a sponsor.")
    assert cw.change_text({"manifest": {"council": {"until": "2030-01-01T00:00:00Z"}}}) == \
        "The founding period is extended to 2030-01-01."
    key = crypto.Identity.generate().key_text
    assert cw.change_text({"list": {"remove": {"list": "nodes", "entry": key}}}) == \
        f"Take {cw.short_key(key)} off the node list."
    assert cw.change_text({"list": {"reserve": "nic"}}).startswith('Reserve the top-level name "nic"')
    assert cw.change_text({"list": {"set": {"grace_days": 20}}}) == \
        "New list rules: a listed entry leaves after 20 days down."
    assert cw.change_text({"list": {"sources": {"files": ["https://codeberg.org/x/{name}"],
                                                "index": ["https://pypi.org/simple/"]}}}) == \
        "Releases are fetched from codeberg.org and pypi.org."
    assert "cannot describe" in cw.change_text({"what": 1, "ever": 2})


def test_a_hearing_where_it_stands():
    closes = datetime(2027, 1, 14, 17, 10, tzinfo=timezone.utc)
    assert cw.hearing_text("open", 0, 3, closes, None) == (
        "Open until 14 Jan 2027, 17:10 UTC. 0 objections so far; 2 would extend the "
        "hearing, 4 would stop it.")
    assert cw.hearing_text("open", 1, 3, closes, None, urgent=True) == (
        "Urgent: open until 14 Jan 2027, 17:10 UTC. 1 objection so far; 4 would stop it.")
    assert cw.hearing_text("passed", 0, 3, closes, closes + timedelta(days=1)) == \
        "Passed on 14 Jan 2027 with 0 objections. It applies from 15 Jan 2027."
    assert "cannot apply" in cw.hearing_text("passed", 0, 3, closes, None, kind="rfc")
    assert cw.hearing_text("failed", 4, 3, closes, None).startswith("Stopped: 4 objections")


def test_a_council_in_a_few_sentences():
    ids = [crypto.Identity.generate() for _ in range(3)]
    founding = cn.Founding(ids[0].public_key, G.replace(year=2029), 9, 2, False)
    body = cn.council_body("unseenet.lists", "channel", seq=1, date=G, founding=founding,
                           members=[cn.Member(i.public_key, G, True) for i in ids],
                           fields={"lists": {**LISTS, "root": "r"}, "announce": {"gateways": "g"}})
    gid = cn.make_council_group_id("unseenet.lists", body)
    m = cn.count_chain(gid, [(i.public_key, body) for i in ids]).current
    me = crypto.Identity.generate().public_key
    who = cw.member_name(m, me)
    assert who(ids[1].key_text) == "member 2" and who(crypto.key_to_text(me)) == "you"
    assert cw.keeps_text(m.data) == \
        "Keeps the network's shared lists: the node list, the root list and the gateway directory."
    lines = cw.summary(m, me, G + timedelta(days=60), who)
    assert lines[0] == "A council of 3: all full members."
    assert lines[1] == ("In its founding period until 2 Nov 2029, or until it has 9 full "
                        "members (6 to go). Founder: member 1.")
    assert "run by the founder" in lines[2] and "ripened to level" in lines[3]
    assert cw.summary(m, ids[0].public_key, G, cw.member_name(m, ids[0].public_key))[1] == \
        "You are a full member."
    assert cw.summary(m, me, G, who, disputed=True, fork_seq=4)[0].startswith("Disputed")
    assert cw.genesis_summary(m, [ids[2].public_key], who) == \
        ["Not a council yet: 2 of 3 members have signed.", "Still to sign: member 3."]
