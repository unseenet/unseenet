"""A council in people's words (UN-RFC 0054, 0020, 0061; unseenet#928 part 2).

A council's groups carry JSON for its replicas: manifests, proposals, objections, log
entries. A person wants a sentence: "The council takes on the gateway directory", "Open
until 14 Jan 2027; 2 objections would extend it". These are made here, once, so that
every front end (the GUI, the TUI, the command line) says the same.

Belongs here: one sentence for a proposal's change, for a hearing's state, and a few for
a council itself. Pure functions over what the caller read; ``who`` turns a key into a
name the person knows (a contact, "member 2"), and is the caller's.

Not here: counting (``core/council.py``, ``core/proposals.py``), reading and posting
(``client/session/council.py``).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime

from . import crypto

Who = Callable[[str], str]

# what each list holds, for a person (UN-RFC 0020 sections 6, 6.8, 10)
LIST_NAMES = {"nodes": "the node list (the nodes clients start from)",
              "root": "the root list (the top-level hierarchies)",
              "entrances": "the entrance list (web entrances to the network)",
              "scribes": "the scribe list (servers that keep releases and their source)",
              "sources": "the sources list (where releases are fetched from)"}
LIST_SHORT = {"nodes": "the node list", "root": "the root list",
              "entrances": "the entrance list", "scribes": "the scribe list",
              "sources": "the sources list"}
# the list rules a council may change (UN-RFC 0020 section 6.6, core/lists.py PARAMS)
PARAM_WORDS = {"announce_days": "an announcement is current for {} days",
               "window_days": "nodes are judged over the last {} days",
               "need_days": "a node must be reached on {} of those days",
               "grace_days": "a listed entry leaves after {} days down",
               "import_days": "an imported entry stays {} days without meeting the rules",
               "max_per_operator": "one operator may have {} entries (0: no limit)",
               "entrance_days": "a new entrance needs {} good days",
               "release_days": "an entrance must serve a new release within {} days"}
GROUP_FIELDS = {"proposals": "proposals", "talk": "talk", "log": "log", "room": "room",
                "claims": "claims", "reports": "reports"}


def short_key(key: str) -> str:
    """``ed25519:b3xthdhc…``: enough to tell keys apart, short enough for a sentence."""
    head, _, rest = key.partition(":")
    return f"{head}:{rest[:8]}…" if rest else key


def day(t: datetime | None) -> str:
    """``2 Nov 2029``."""
    return "" if t is None else f"{t.day} {t:%b %Y}"


def moment(t: datetime | None) -> str:
    """``14 Jan 2027, 17:10 UTC``."""
    return "" if t is None else f"{day(t)}, {t:%H:%M} UTC"


def _plural(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else (many or one + 's')}"


def _and(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


# --- what a proposal changes (UN-RFC 0061 section 4) --------------------------------------

def change_text(change: dict, current: dict | None = None) -> str:
    """One sentence, or a few joined, for a proposal's ``change``. ``current`` is the
    council manifest's data as it is, so that only what is new is named."""
    try:
        (kind, arg), = change.items()
    except (AttributeError, ValueError):
        return "A change this client cannot describe; see the proposal itself."
    if kind == "manifest" and isinstance(arg, dict):
        return _manifest_text(arg, current or {})
    if kind == "list" and isinstance(arg, dict):
        return _list_text(arg)
    if kind in ("endorse", "retire") and isinstance(arg, dict):
        group = arg.get("group") or arg.get("name") or "a group"
        return (f"The council endorses {group} in the hierarchy it maintains." if kind == "endorse"
                else f"The council retires {group} from the hierarchy it maintains.")
    if kind == "rfc" and isinstance(arg, dict):
        number = arg.get("number") or arg.get("rfc")
        what = {"publish": "publishes", "replace": "replaces", "obsolete": "obsoletes"}
        verb = next((v for k, v in what.items() if k in arg), "changes")
        return f"The council {verb} UN-RFC {number}." if number else \
            "The council changes the UN-RFC series."
    return "A change this client cannot describe; see the proposal itself."


def proposed_on(chain, seq: int) -> dict:
    """The manifest a proposal was made from (its ``seq``), to describe its change
    against: after it passed, the current one already has what it added."""
    counted = list(getattr(chain, "counted", None) or [])
    if 1 <= seq <= len(counted):
        return counted[seq - 1].data
    return counted[-1].data if counted else {}


def _manifest_text(m: dict, cur: dict) -> str:
    fields = m.get("fields") or {}
    params = m.get("council") or {}
    out = []
    lists = fields.get("lists")
    if isinstance(lists, dict):
        old = cur.get("lists") or {}
        new = [k for k in lists if k not in old]
        gone = [k for k in old if k not in lists]
        if new:
            out.append("The council takes on " + _and([LIST_NAMES.get(k, f"the {k} list")
                                                       for k in new]) + ".")
        if gone:
            out.append("The council gives up " + _and([LIST_SHORT.get(k, f"the {k} list")
                                                      for k in gone]) + ".")
        if not new and not gone and lists != old:
            out.append("The council moves one of its lists to another group.")
    announce = fields.get("announce")
    if isinstance(announce, dict):
        old = cur.get("announce") or {}
        for k in announce:
            if k in old:
                continue
            out.append("The council keeps the gateway directory, where gateways announce "
                       "themselves." if k == "gateways" else
                       f"The council keeps the group where {k} announce themselves.")
    if "title" in fields:
        out.append(f"The council's title becomes \"{fields['title']}\".")
    if "posters" in fields:
        out.append("Who may post in the council group changes.")
    if isinstance(fields.get("min_software"), dict):
        need = _and([f"{k} {v}" for k, v in sorted(fields["min_software"].items())])
        out.append(f"Servers older than {need} are no longer listed." if need else
                   "No software version is too old to be listed any more.")
    if isinstance(fields.get("publishers"), list) and "lists" not in fields:
        out.append(f"The council keeps the releases of "
                   f"{_plural(len(fields['publishers']), 'publisher')}.")
    for k, label in GROUP_FIELDS.items():
        if k in fields:
            out.append(f"The council's {label} group changes.")
    if "min_level" in params:
        out.append(f"Keys must be ripened to level {params['min_level']} to join the "
                   "council or object.")
    if "sponsors" in params:
        n = params["sponsors"]
        out.append("Anybody may join without a sponsor." if n == 0 else
                   f"A newcomer needs {_plural(n, 'sponsor')} among the full members.")
    if "max_probation" in params:
        out.append(f"At most {params['max_probation']} members on probation at a time.")
    if "until" in params:
        out.append(f"The founding period is extended to {params['until'][:10]}.")
    if not out:
        known = set(LIST_NAMES) | {"lists", "announce", "title", "posters", "min_software",
                                   "publishers", "imports", *GROUP_FIELDS}
        rest = sorted(set(fields) - known)
        out.append("The council changes " + _and(rest) + "." if rest else
                   "The council changes a detail of its manifest.")
    return " ".join(out)


def _list_text(c: dict) -> str:
    try:
        (op, arg), = c.items()
    except ValueError:
        return "A decision on one of the council's lists."
    if op in ("remove", "restore") and isinstance(arg, dict):
        where = LIST_SHORT.get(arg.get("list"), "a list")
        entry = arg.get("entry", "")
        entry = short_key(entry) if entry.startswith("ed25519:") else entry
        return f"Take {entry} off {where}." if op == "remove" else f"Put {entry} back on {where}."
    if op == "reserve":
        return f"Reserve the top-level name \"{arg}\", so that nobody can claim it."
    if op == "unreserve":
        return f"The top-level name \"{arg}\" may be claimed again."
    if op == "set" and isinstance(arg, dict):
        rules = [PARAM_WORDS.get(k, k + ": {}").format(v) for k, v in sorted(arg.items())]
        return "New list rules: " + _and(rules) + "."
    if op == "sources" and isinstance(arg, dict):
        from urllib.parse import urlsplit
        hosts = list(dict.fromkeys(urlsplit(u).hostname or u
                                   for u in (arg.get("files") or []) + (arg.get("index") or [])))
        return "Releases are fetched from " + _and(hosts) + "." if hosts else \
            "The places releases are fetched from change."
    return "A decision on one of the council's lists."


# --- a hearing (UN-RFC 0061 sections 5-7) -------------------------------------------------

def extend_at(active: int) -> int:
    """How many objections extend a hearing: more than half the active members."""
    return active // 2 + 1


def stop_at(active: int) -> int:
    """How many objections stop a proposal: more than the active members."""
    return active + 1


def hearing_text(state: str, objections: int, active: int, closes: datetime,
                 applies: datetime | None, urgent: bool = False, kind: str = "manifest",
                 applied_kinds: tuple[str, ...] = ("manifest", "list")) -> str:
    """Where a hearing stands, in a sentence or two."""
    got = _plural(objections, "objection")
    if state == "open":
        if urgent:
            return (f"Urgent: open until {moment(closes)}. {got} so far; "
                    f"{stop_at(active)} would stop it.")
        return (f"Open until {moment(closes)}. {got} so far; {extend_at(active)} would "
                f"extend the hearing, {stop_at(active)} would stop it.")
    if state == "extended":
        return (f"Extended to {moment(closes)} because of the objections. {got} so far; "
                f"{stop_at(active)} would stop it.")
    if state == "failed":
        return f"Stopped: {got} when the hearing closed on {day(closes)}."
    if state == "passed":
        text = f"Passed on {day(closes)} with {got}."
        if kind not in applied_kinds:
            return text + " This software cannot apply such a change yet."
        return text + (f" It applies from {day(applies)}." if applies else "")
    return state


# --- a council ----------------------------------------------------------------------------

def keeps_text(data: dict) -> str:
    """What a council is for, from its manifest's fields."""
    lists = data.get("lists")
    if isinstance(lists, dict):
        names = [LIST_SHORT.get(k, f"the {k} list") for k in lists]
        if isinstance(data.get("announce"), dict) and "gateways" in data["announce"]:
            names.append("the gateway directory")
        return "Keeps the network's shared lists: " + _and(names) + "."
    if data.get("claims"):
        return "Gives out names by public rules: who gets which name, and for how long."
    return "A group run by a council of members instead of one owner."


def summary(m, me: bytes, now: datetime, who: Who | None = None, *,
            disputed: bool = False, fork_seq: int | None = None) -> list[str]:
    """A counted council manifest in a few sentences for a person (UN-RFC 0054 sections
    3, 19, 22)."""
    who = who or short_key
    full, probation = len(m.full), len(m.members) - len(m.full)
    lines = []
    if disputed:
        lines.append(f"Disputed: two different manifests number {fork_seq or '?'} both count, "
                     "so keys are stolen or misused. Nothing new is applied.")
    lines.append(f"A council of {len(m.members)}: " +
                 ("all full members." if not probation else
                  f"{full} full, {probation} on probation."))
    you = m.member(me)
    if you is not None:
        lines.append("You are a full member." if you.full else "You are a member on probation.")
    f = m.founding
    if f is not None:
        founder = who(crypto.key_to_text(f.founder))
        if f.renounced:
            lines.append(f"The founder ({founder}) gave up the founding period.")
        elif m.founding_lasts(now):
            missing = max(0, f.size - full)
            lines.append(f"In its founding period until {day(f.until)}, or until it has "
                         f"{f.size} full members ({missing} to go). Founder: {founder}.")
            lines.append("Until others join, every seat may be run by the founder.")
        else:
            lines.append("Its founding period is over.")
    sponsors = ("no sponsor" if not m.sponsors else _plural(m.sponsors, "sponsor"))
    lines.append(f"Anybody can ask to join by running a shadow with a key ripened to level "
                 f"{m.min_level}; it needs {sponsors}.")
    return lines


def genesis_summary(m, missing: list[bytes], who: Who | None = None) -> list[str]:
    """A genesis that does not count yet: who still has to sign."""
    who = who or short_key
    signed = len(m.members) - len(missing)
    return [f"Not a council yet: {signed} of {len(m.members)} members have signed.",
            "Still to sign: " + _and([who(crypto.key_to_text(k)) for k in missing]) + "."]


def member_name(m, me: bytes, contact: Callable[[str], str | None] | None = None) -> Who:
    """``who`` for a council: you, a contact's name, "member N" in the manifest's
    order, or a short key."""
    order = {crypto.key_to_text(x.key): i + 1 for i, x in enumerate(m.members)}
    mine = crypto.key_to_text(me)

    def who(key: str) -> str:
        if key == mine:
            return "you"
        name = contact(key) if contact else None
        if name:
            return name
        if key in order:
            return f"member {order[key]}"
        return short_key(key)
    return who


# --- the log (UN-RFC 0061 section 8) ------------------------------------------------------

def manifest_change_text(before, after, who: Who | None = None) -> str:
    """What one counted council manifest changed, from the one before it."""
    who = who or short_key
    old = {x.key: x for x in before.members}
    new = {x.key: x for x in after.members}
    for k, x in new.items():
        if k not in old:
            how = ("at the founder's request" if x.by == "founder" else
                   "after running as a shadow that agreed with the council")
            return f"{who(crypto.key_to_text(k))} joined the council on probation, {how}."
    for k in old:
        if k not in new:
            return f"{who(crypto.key_to_text(k))} left the council."
    for k, x in new.items():
        if x.full and not old[k].full:
            return f"{who(crypto.key_to_text(k))} is a full member now: the probation is over."
    bf, af = before.founding, after.founding
    if af is not None and bf != af:
        if af.renounced and not (bf and bf.renounced):
            return "The founder gave up the founding period."
        return f"The founding period now lasts until {day(af.until)}."
    fields = {k: after.data[k] for k in after.data
              if k not in ("council", "serial") and before.data.get(k) != after.data.get(k)}
    params = {k: getattr(after, k) for k in ("min_level", "max_probation", "sponsors")
              if getattr(before, k) != getattr(after, k)}
    if not fields and not params:
        return "The council's manifest was renewed; nothing a person sees changed."
    return "Now in force: " + _manifest_text({"fields": fields, "council": params}, before.data)


def log_kind(subject: str) -> str:
    """The kind of a log entry, from its subject: ``hearing-open``, ``hearing-extended``,
    ``hearing-closed``, ``not-applied``, ``fork``, ``council``, ``founding``,
    ``inactive-soon`` or ``other``."""
    words = subject.split()
    if len(words) == 3 and words[0] == "hearing" and words[2] in ("open", "extended", "closed"):
        return f"hearing-{words[2]}"
    if len(words) == 4 and words[:1] == ["proposal"] and words[2:] == ["not", "applied"]:
        return "not-applied"
    if words[:2] == ["fork", "at"]:
        return "fork"
    if len(words) == 2 and words[0] in ("council", "founding") and words[1].isdigit():
        return words[0]
    if len(words) == 4 and words[:2] == ["inactive", "soon"]:
        return "inactive-soon"
    return "other"


def log_text(subject: str, body: str, chain=None, changes: dict[str, str] | None = None,
             who: Who | None = None) -> str:
    """One log entry in a sentence. ``chain`` (the council's counted manifests) and
    ``changes`` (proposal id -> its change in words) fill in what the subject names;
    without them the sentence is vaguer, never wrong. The replica's own text is used
    only for what the subject cannot say (whether a hearing passed)."""
    who = who or short_key
    changes = changes or {}
    kind = log_kind(subject)
    words = subject.split()
    if kind.startswith("hearing-") or kind == "not-applied":
        pid = words[1]
        what = changes.get(pid)
        about = f": {what}" if what else f" (proposal {pid})."
        if kind == "hearing-open":
            return "A hearing opened" + about
        if kind == "hearing-extended":
            return "A hearing was extended because of the objections" + about
        if kind == "not-applied":
            return "A proposal passed but could not be applied" + about
        found = re.search(r"the proposal (passed|failed)", body)
        objections = re.match(r"(\d+) objections?", body.strip())
        n = f" with {_plural(int(objections.group(1)), 'objection')}" if objections else ""
        if found and found.group(1) == "failed":
            return f"A proposal was stopped by objections{n}" + about
        if found:
            return f"A proposal passed{n}" + about
        return "A hearing closed" + about
    if kind == "fork":
        return (f"Two different council manifests number {words[2]} both count: keys are "
                "stolen or misused. Nothing new is applied.")
    counted = list(getattr(chain, "counted", None) or [])
    if kind == "council":
        n = int(words[1])
        if 2 <= n <= len(counted):
            return manifest_change_text(counted[n - 2], counted[n - 1], who)
        return f"The council's manifest number {n} counts."
    if kind == "founding":
        n = int(words[1])
        f = counted[n - 1].founding if 1 <= n <= len(counted) else None
        if f is not None:
            missing = max(0, f.size - len(counted[n - 1].full))
            return (f"The council is in its founding period until {day(f.until)}, or until "
                    f"it has {f.size} full members ({missing} to go).")
        return "The council is in its founding period."
    if kind == "inactive-soon":
        return (f"{who(words[2])} stops counting as an active member on {words[3]}, unless "
                "they write in the council's talk or proposals group. Their replica keeps "
                "working.")
    first = body.strip().splitlines()[0] if body.strip() else subject
    return first[:300]


def log_entries(posts, members: set[str], chain=None, changes: dict[str, str] | None = None,
                who: Who | None = None) -> list[dict]:
    """The log as a person reads it: every replica posts each entry, so entries with one
    subject are shown once (UN-RFC 0061 section 8), with who posted them; posts by keys
    that were never members are left out, and of the founding period only the newest.
    ``posts`` have ``subject``, ``author_key``, ``date``, ``body``, ``message_id`` and,
    when known, ``number``. Newest first, by date and then article number."""
    who = who or short_key
    seen: dict[str, dict] = {}
    # ``Date`` is rounded: within one, the article numbers say what came after
    def order(p):
        return (p.date, getattr(p, "number", 0) or 0, p.message_id)
    for p in sorted(posts, key=order):
        if p.author_key not in members or not p.subject:
            continue
        e = seen.get(p.subject)
        if e is None:
            seen[p.subject] = e = {"subject": p.subject, "kind": log_kind(p.subject),
                                   "date": p.date, "by": [], "message_ids": [], "_at": order(p),
                                   "text": log_text(p.subject, p.body, chain, changes, who)}
        if p.author_key not in e["by"]:
            e["by"].append(p.author_key)
        e["message_ids"].append(p.message_id)
    out = sorted(seen.values(), key=lambda e: e["_at"], reverse=True)
    # the founding period is posted again with every manifest: the newest says it all
    first = next((e for e in out if e["kind"] == "founding"), None)
    out = [e for e in out if e["kind"] != "founding" or e is first]
    for e in out:
        e["by_names"] = [who(k) for k in e["by"]]
        del e["_at"]
    return out


# --- the replicas' measurements (UN-RFC 0020 section 7) -----------------------------------

def reports_by_day(reports, who: Who | None = None, days: int = 7) -> list[dict]:
    """A list council's daily reports as a person reads them, newest day first, at most
    ``days`` days: for each day a sentence on whether the members saw the same, and one
    per member. ``reports`` are ``core.lists.Report`` of the council's members; of one
    member's reports for one day, the newest counts."""
    who = who or short_key
    newest: dict[tuple, object] = {}
    for r in sorted(reports, key=lambda r: (r.date.timestamp() if r.date else 0, r.message_id)):
        newest[(r.day, r.key)] = r
    by_day: dict = {}
    for (d, _), r in newest.items():
        by_day.setdefault(d, []).append(r)
    out = []
    for d in sorted(by_day, reverse=True)[:days]:
        rs = sorted(by_day[d], key=lambda r: who(r.key))
        members = []
        for r in rs:
            total = len(r.reached) + len(r.missed)
            text = f"{who(r.key)} reached {len(r.reached)} of {total}"
            if r.missed:
                gone = sorted(r.missed)
                text += " (missed " + _and([short_key(k) for k in gone[:3]]) + \
                    (f" and {len(gone) - 3} more" if len(gone) > 3 else "") + ")"
            members.append({"key": r.key, "name": who(r.key), "reached": len(r.reached),
                            "missed": sorted(r.missed), "text": text + "."})
        sets = {r.reached for r in rs}
        when = f"{d.day} {d:%b %Y}"
        if len(rs) == 1:
            text = f"{when}: only {who(rs[0].key)} reported."
        elif len(sets) == 1:
            text = (f"{when}: all {len(rs)} members reached the same "
                    f"{_plural(len(rs[0].reached), 'entry', 'entries')}.")
        else:
            seen_by_some = set().union(*sets) - set.intersection(*map(set, sets))
            text = (f"{when}: the members saw it differently: "
                    f"{_plural(len(seen_by_some), 'entry was', 'entries were')} reached by some "
                    "and not by others. One member with a bad connection can neither keep a "
                    "dead entry on the list nor take a live one off.")
        out.append({"date": d.isoformat(), "text": text, "members": members})
    return out


# --- who wants to join (UN-RFC 0054 sections 10, 11, 13.1, 19) ----------------------------

def candidate_text(c: dict, min_level: int, sponsors_needed: int, who: Who | None = None,
                   founding: bool = False) -> list[str]:
    """A shadow that may become a member, in a few sentences. ``c`` has ``key``,
    ``reported`` (days with a report among the last ``window``), ``window``, ``need``,
    ``level``, ``sponsors`` (keys), ``founder_asked`` and ``objections``."""
    who = who or short_key
    lines = [f"{who(c['key'])} runs a shadow: it repeats the council's work in public. It "
             f"reported on {c['reported']} of the last {c['window']} settled days; "
             f"{c['need']} are needed."]
    if c.get("founder_asked") and founding:
        lines.append("The founder asked to admit it: then 7 days as a shadow that agrees "
                     "with the council are enough.")
    level = c.get("level")
    if level is None:
        lines.append(f"Its key's ripening is not known here; the council needs level {min_level}.")
    elif level < min_level:
        lines.append(f"Its key is ripened to level {level}; the council needs {min_level}.")
    if sponsors_needed:
        got = len(c.get("sponsors") or [])
        names = _and([who(k) for k in c.get("sponsors") or []])
        lines.append(f"Sponsored by {names} ({got} of {sponsors_needed})." if got else
                     f"It needs {_plural(sponsors_needed, 'sponsor')} among the full members.")
    n = len(c.get("objections") or [])
    if n:
        lines.append(f"{_plural(n, 'objection')} - shown so that members who might hold "
                     "their replica have the reasons in front of them. Objections do not "
                     "stop anybody by themselves.")
    lines.append("The replicas check by themselves whether its decisions agree with the "
                 "council's.")
    return lines


# --- public claims (UN-RFC 0054 section 8, UN-RFC 0020 section 5.2) ----------------------

NAME_DONE = {"claim": "was given to {who}", "renew": "was renewed for {who}",
             "transfer": "was moved to {to}", "release": "was released by {who}"}
NAME_ASKED = {"claim": "{who} asks for the name {name}", "renew": "{who} renews the name {name}",
              "transfer": "{who} moves the name {name} to {to}",
              "release": "{who} gives up the name {name}"}
HIER_ASKED = {"claim": "{who} claims the top-level hierarchy {name}",
              "renew": "{who} renews the top-level hierarchy {name}",
              "change": "{who} changes the top-level hierarchy {name}",
              "release": "{who} gives up the top-level hierarchy {name}"}


def claim_text(state: str, claim: dict | None, sender: str, who: Who | None = None, *,
               hierarchy: bool = False, expires: datetime | None = None) -> str:
    """One public claim in a sentence. ``state``: ``hidden`` (its reveal has not come,
    and may not for an hour), ``lapsed``, ``waiting`` (shown, being handled), ``given``
    (a certificate came), ``answered`` (handled; the replicas answer the claimant
    privately, and published no certificate)."""
    who = who or short_key
    if state == "hidden":
        return ("Somebody asked for a " + ("top-level hierarchy" if hierarchy else "name") +
                ". What they asked for stays hidden for at least an hour, so that nobody can "
                "get in ahead of them.")
    if state == "lapsed":
        return "A request was never shown within seven days, and lapsed."
    claim = claim or {}
    action, name = claim.get("action", "claim"), claim.get("name", "?")
    to = who(claim["to"]) if claim.get("to") else "another key"
    asked = (HIER_ASKED if hierarchy else NAME_ASKED).get(action, "{who} asks about {name}")
    text = asked.format(who=who(sender), name=name, to=to) + "."
    if hierarchy:
        return text + " The result shows in the root list."
    if state == "given":
        done = NAME_DONE.get(action, "was decided").format(who=who(sender), to=to)
        return f"The name {name} {done}" + (f", until {day(expires)}." if expires and action != "release" else ".")
    if state == "answered":
        return text + " The replicas answered privately; no certificate was published."
    return text + " The replicas are handling it."
