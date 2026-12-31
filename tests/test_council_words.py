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


class Post:
    def __init__(self, n, subject, author, date, body="", number=0):
        self.message_id, self.subject, self.author_key, self.date, self.body = \
            f"<{n}@x>", subject, author, date, body
        self.number = number


def test_the_log_once_in_sentences():
    ids = [crypto.Identity.generate() for _ in range(3)]
    members = [cn.Member(i.public_key, G, True) for i in ids]
    founding = cn.Founding(ids[0].public_key, G.replace(year=2029), 9, 2, False)
    first = cn.council_body("unseenet.lists", "channel", seq=1, date=G, members=members,
                            founding=founding, fields={"lists": LISTS})
    gid = cn.make_council_group_id("unseenet.lists", first)
    m1 = cn.CouncilManifest.from_body(gid, first)
    later = G + timedelta(days=15)
    second = cn.next_body(m1, date=later, lists={**LISTS, "root": "r"})
    chain = cn.count_chain(gid, [(i.public_key, b) for i in ids for b in (first, second)])
    assert len(chain.counted) == 2
    keys = [i.key_text for i in ids]
    stranger = crypto.Identity.generate().key_text
    closed = "0 objections from ripened keys against 3 active members: the proposal passed.\n"
    posts = ([Post(f"c{k}", "hearing p1 closed", key, later, closed) for k, key in enumerate(keys)]
             + [Post(f"m{k}", "council 2", key, later + timedelta(minutes=k)) for k, key in enumerate(keys)]
             + [Post("f", "founding 1", keys[0], G), Post("f0", "founding 1", keys[1], G),
                Post("f2", "founding 2", keys[0], later), Post("x", "council 2", stranger, later),
                Post("i", f"inactive soon {keys[2]} 2027-01-20", keys[1], later)])
    who = cw.member_name(chain.current, ids[0].public_key)
    entries = cw.log_entries(posts, set(keys), chain,
                             {"p1": "The council takes on the root list."}, who)
    by = {e["subject"]: e for e in entries}
    assert len(entries) == 4             # once each; not the stranger's; the newest founding
    assert by["hearing p1 closed"]["text"] == \
        "A proposal passed with 0 objections: The council takes on the root list."
    assert by["hearing p1 closed"]["by_names"] == ["you", "member 2", "member 3"]
    assert by["council 2"]["text"] == \
        "Now in force: The council takes on the root list (the top-level hierarchies)."
    assert by["council 2"]["message_ids"] == ["<m0@x>", "<m1@x>", "<m2@x>"]
    assert "founding 1" not in by                               # said again in founding 2
    assert by["founding 2"]["text"].startswith("The council is in its founding period until 2 Nov 2029")
    assert by["inactive soon " + keys[2] + " 2027-01-20"]["text"].startswith(
        "member 3 stops counting as an active member on 2027-01-20")
    assert entries[0]["date"] >= entries[-1]["date"]            # newest first
    # one rounded Date: the article numbers say what came after
    same = [Post("z1", "hearing p1 closed", keys[0], later, closed, number=10),
            Post("z2", "council 2", keys[0], later, number=11)]
    assert [e["subject"] for e in cw.log_entries(same, set(keys), chain)] == ["council 2", "hearing p1 closed"]
    assert cw.log_text("hearing zz open", "", None, {}) == "A hearing opened (proposal zz)."
    assert cw.log_text("fork at 7", "").startswith("Two different council manifests number 7")
    assert cw.log_text("something new", "First line\nmore") == "First line"


def test_measurements_in_sentences():
    from datetime import date
    from unseenet.core import lists as ls
    n1, n2, n3 = (crypto.Identity.generate().key_text for _ in range(3))
    d = date(2026, 12, 30)
    at = datetime(2026, 12, 31, 1, tzinfo=timezone.utc)
    rs = [ls.Report("ed25519:m1", d, frozenset({n1, n2}), frozenset({n3}), date=at, message_id="<1@x>"),
          ls.Report("ed25519:m2", d, frozenset({n1, n2}), frozenset({n3}), date=at, message_id="<2@x>")]
    who = {"ed25519:m1": "member 1", "ed25519:m2": "member 2"}.get
    (day,) = cw.reports_by_day(rs, who)
    assert day["text"] == "30 Dec 2026: all 2 members reached the same 2 entries."
    assert day["members"][0]["text"] == f"member 1 reached 2 of 3 (missed {cw.short_key(n3)})."
    rs.append(ls.Report("ed25519:m2", d, frozenset({n1}), frozenset({n2, n3}),
                        date=at + timedelta(hours=1), message_id="<3@x>"))   # its newest counts
    (day,) = cw.reports_by_day(rs, who)
    assert "saw it differently: 1 entry was reached by some" in day["text"]


def test_a_candidate_in_sentences():
    c = {"key": "ed25519:s", "reported": 41, "window": 60, "need": 55, "level": 2,
         "sponsors": ["ed25519:m1"], "founder_asked": True, "objections": [{"key": "x"}]}
    lines = cw.candidate_text(c, 4, 2, lambda k: {"ed25519:m1": "member 1"}.get(k, "the shadow"),
                              founding=True)
    assert lines[0].startswith("the shadow runs a shadow") and "41 of the last 60" in lines[0]
    assert "The founder asked" in lines[1]
    assert lines[2] == "Its key is ripened to level 2; the council needs 4."
    assert lines[3] == "Sponsored by member 1 (1 of 2)."
    assert lines[4].startswith("1 objection")


def test_claims_in_sentences():
    when = datetime(2027, 3, 1, tzinfo=timezone.utc)
    who = {"ed25519:u": "Sonia"}.get
    assert "hidden for at least an hour" in cw.claim_text("hidden", None, "ed25519:u", who)
    assert cw.claim_text("lapsed", None, "ed25519:u", who).startswith("A request was never shown")
    claim = {"action": "claim", "name": "sonia"}
    assert cw.claim_text("given", claim, "ed25519:u", who, expires=when) == \
        "The name sonia was given to Sonia, until 1 Mar 2027."
    assert cw.claim_text("waiting", claim, "ed25519:u", who) == \
        "Sonia asks for the name sonia. The replicas are handling it."
    assert "answered privately" in cw.claim_text("answered", claim, "ed25519:u", who)
    assert cw.claim_text("waiting", {"action": "claim", "name": "dk"}, "ed25519:u", who,
                         hierarchy=True) == \
        "Sonia claims the top-level hierarchy dk. The result shows in the root list."
