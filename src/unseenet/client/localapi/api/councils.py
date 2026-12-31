"""Councils (UN-RFC 0054, 0061) for front ends: a council in plain fields, its hearings,
and what a person posts in one - their copy of a manifest, and the founder's, a member's
or anybody's acts. The same as ``unseenet council show|hearings|sign|admit|renounce|
resign|sponsor|unsponsor|object`` (#841, #578).

Belongs here: ``GET /api/councils``, ``GET /api/council``, ``GET /api/council/hearings``,
``GET /api/council/log``, ``GET /api/council/reports``, ``GET /api/council/candidates``,
``GET /api/council/claims``,
``POST /api/council``.
The rules are the session's (``Session.council_*``) and the core's (``core/council.py``).

Part of ``LocalAPI`` (see __init__.py)."""

from __future__ import annotations

from datetime import datetime, timezone

from . import *  # noqa: F403  - the module's names, as when this was one file

ACTIONS = ("preview", "sign", "admit", "renounce", "resign", "sponsor", "unsponsor", "object")
_DONE = {"admit": "Asked the council's replicas to admit {key}. They do it once it has run "
                  "as a shadow for 7 days, agreeing.",
         "renounce": "The founding period is given up.",
         "resign": "You stepped down. The other members' replicas remove your key.",
         "sponsor": "You sponsor {key}.",
         "unsponsor": "Your sponsorship of {key} is taken back.",
         "object": "Your objection is posted. Everybody can see it."}


def _iso(t) -> str | None:
    return t.isoformat() if t is not None else None


def council_fields(m, me: bytes, disputed: bool = False) -> dict:
    """A council manifest as plain fields, for a person: who is in it, how newcomers
    come in, the founding period (UN-RFC 0054 sections 3, 11, 19, 21)."""
    from ....core import council as cn
    f = m.founding
    members = [{"key": crypto.key_to_text(x.key), "full": x.full, "joined": _iso(x.joined),
                "by_founder": x.by == "founder", "you": x.key == me} for x in m.members]
    you = m.member(me)
    return {"group": m.group_id, "counts": True, "name": m.name, "type": m.type,
            "title": m.data.get("title", ""), "seq": m.seq, "date": _iso(m.date),
            "members": members, "full": len(m.full), "min_level": m.min_level,
            "sponsors": m.sponsors, "max_probation": m.max_probation,
            "founding": None if f is None else {
                "founder": crypto.key_to_text(f.founder), "you": f.founder == me,
                "until": _iso(f.until), "size": f.size, "renounced": f.renounced,
                "lasts": m.founding_lasts(datetime.now(timezone.utc))},
            "room": m.room, "claims": m.data.get("claims"),
            "proposals": m.data.get("proposals"),
            "you": None if you is None else ("full member" if you.full
                                             else "member on probation"),
            "disputed": disputed, "kind": "list council" if m.data.get("lists") else
            ("registrar" if m.data.get("claims") else "council"),
            "max_members": cn.MAX_MEMBERS}


def in_words(out: dict, m, me: bytes, session, chain=None) -> dict:
    """Add what a person reads (#928): ``keeps``, ``summary`` (sentences) and each
    member's ``name`` - "you", a contact's name or "member N"."""
    from ....core import council_words as cw
    who = cw.member_name(m, me, getattr(session, "contact_name", None))
    for x in out["members"]:
        x["name"] = who(x["key"])
    if out.get("founding"):
        out["founding"]["name"] = who(out["founding"]["founder"])
    out["keeps"] = cw.keeps_text(m.data)
    if out.get("counts") is False:
        out["summary"] = cw.genesis_summary(m, [crypto.key_from_text(k) for k in out["missing"]],
                                            who)
    else:
        out["summary"] = cw.summary(m, me, datetime.now(timezone.utc), who,
                                    disputed=out.get("disputed", False),
                                    fork_seq=getattr(chain, "fork_seq", None))
    return out


class Councils:
    async def council(self, gid: str) -> dict:
        """``GET /api/council?group=``: the current manifest in plain fields, ``counts``
        true; with ``disputed`` when two count for one number (nothing new applies).
        For a genesis not every member has signed: ``counts`` false, its fields, and
        ``missing``, the keys still to sign."""
        from ....core.council import CouncilManifest, count_chain
        s = self._ready()
        if not gid:
            raise SessionError("which council? (group)")
        copies = await s.council_copies(gid)
        chain = count_chain(gid, copies)
        me = s.identity().public_key
        if chain.current is not None:
            return in_words(council_fields(chain.current, me, chain.disputed), chain.current,
                            me, s, chain)
        for _, body in copies:
            try:
                m = CouncilManifest.from_body(gid, body)
            except Exception:  # noqa: BLE001  - not one we can show
                continue
            if m.seq != 1:
                continue
            signed = {a for a, b in copies if b.rstrip("\n").rstrip("\r") == m.body}
            out = council_fields(m, me)
            out.update(counts=False, missing=[crypto.key_to_text(k) for k in m.keys
                                              if k not in signed])
            return in_words(out, m, me, s)
        raise NotFound("no council manifest for that group on your nodes")

    async def council_hearings(self, gid: str) -> dict:
        """``GET /api/council/hearings?group=``: the council's proposals that count, with
        their state and objections so far (UN-RFC 0061), newest last."""
        from ....core import council_words as cw
        s = self._ready()
        hs = await s.council_hearings(gid)
        if not hs:
            return {"group": gid, "hearings": []}
        chain = await s.council_chain(gid)
        cur = chain.current
        me = s.identity().public_key
        who = cw.member_name(cur, me, getattr(s, "contact_name", None))
        level = s.published_level()
        can = (True, "") if (level or 0) >= cur.min_level else (
            False, f"Your key is ripened to level {level or 0}; objections count from level "
                   f"{cur.min_level}. Let it ripen first.")
        out = []
        for h in hs:
            open_ = h["state"] in ("open", "extended")
            out.append({**h, "closes": _iso(h["closes"]), "applies": _iso(h["applies"]),
                        "text": cw.change_text(h["change"], cw.proposed_on(chain, h["seq"])),
                        "state_text": cw.hearing_text(h["state"], h["objections"], h["active"],
                                                      h["closes"], h["applies"], h["urgent"],
                                                      h["kind"]),
                        "extend_at": None if h["urgent"] else cw.extend_at(h["active"]),
                        "stop_at": cw.stop_at(h["active"]),
                        "objectors": [{**o, "name": who(o["key"]), "date": _iso(o["date"])}
                                      for o in h["objectors"]],
                        "can_object": open_ and can[0],
                        "why_not": "" if not open_ else can[1]})
        return {"group": gid, "hearings": out}

    async def councils(self) -> dict:
        """``GET /api/councils``: the councils this client relies on and those it knows,
        each in a line - what it keeps, how many members, whether you are one, and how
        many hearings are open now, so a front end can show where something waits for
        people (UN-RFC 0061 section 5). ``counts`` false when no node of yours holds a
        manifest that counts yet; the project's councils are ``project``."""
        from ....core import council_words as cw
        from ....known_nodes import LISTS_COUNCIL, NAMES_COUNCIL
        s = self._ready()
        me = s.identity().public_key
        out = []
        for gid in s.known_councils():
            entry = {"group": gid, "name": gid.partition("@")[0],
                     "project": gid in (NAMES_COUNCIL, LISTS_COUNCIL), "counts": False}
            try:
                chain = await s.council_chain(gid)
            except SessionError:
                chain = None
            cur = chain.current if chain else None
            if cur is None:
                entry["keeps"] = "Not on your nodes yet."
                out.append(entry)
                continue
            try:
                hs = await s.council_hearings(gid)
            except SessionError:
                hs = []
            you = cur.member(me)
            entry.update(counts=True, title=cur.data.get("title", ""), keeps=cw.keeps_text(cur.data),
                         members=len(cur.members), full=len(cur.full), disputed=chain.disputed,
                         you=None if you is None else ("full member" if you.full
                                                       else "member on probation"),
                         open_hearings=sum(h["state"] in ("open", "extended") for h in hs),
                         talk=cur.data.get("talk"))
            out.append(entry)
        return {"councils": out}

    async def council_log(self, gid: str) -> dict:
        """``GET /api/council/log?group=``: what the council's replicas did, newest first,
        each entry once in a sentence (``text``), with ``kind``, ``date``, the members
        whose replicas posted it (``by``, ``by_names``) and their ``message_ids``, so the
        articles themselves are one step away (UN-RFC 0061 section 8)."""
        s = self._ready()
        if not gid:
            raise SessionError("which council? (group)")
        entries = await s.council_log(gid)
        return {"group": gid, "entries": [{**e, "date": _iso(e["date"])} for e in entries]}

    async def council_reports(self, gid: str) -> dict:
        """``GET /api/council/reports?group=``: a list council's measurements of the last
        days, newest first - ``{"date", "text", "members": [{"key", "name", "reached",
        "missed", "text"}]}`` (UN-RFC 0020 section 7). Empty for a council without
        reports."""
        s = self._ready()
        if not gid:
            raise SessionError("which council? (group)")
        return {"group": gid, "days": await s.council_reports(gid)}

    async def council_candidates(self, gid: str) -> dict:
        """``GET /api/council/candidates?group=``: who wants to join - each shadow with
        ``reported`` of ``window`` days (``need``), ``level``, ``sponsors``,
        ``founder_asked``, ``objections`` and ``text`` (sentences) - and ``members``, the
        objections to members by key (UN-RFC 0054 sections 10, 11, 13.1, 19)."""
        s = self._ready()
        if not gid:
            raise SessionError("which council? (group)")
        got = await s.council_candidates(gid)

        def dated(os):
            return [{**o, "date": _iso(o["date"])} for o in os]
        return {"group": gid,
                "candidates": [{**c, "objections": dated(c["objections"])} for c in got["candidates"]],
                "members": {k: dated(v) for k, v in got["members"].items()}}

    async def council_claims(self, gid: str) -> dict:
        """``GET /api/council/claims?group=``: the public claims of the last 30 days,
        newest first - names for a registrar, top-level hierarchies for a list council -
        each ``{"id", "date", "state", "sender", "action", "name", "expires", "text"}``
        (UN-RFC 0054 section 8, UN-RFC 0020 section 5.2)."""
        s = self._ready()
        if not gid:
            raise SessionError("which council? (group)")
        return {"group": gid, "claims": [{**c, "date": _iso(c["date"]), "expires": _iso(c["expires"])}
                                         for c in await s.council_claims(gid)]}

    async def council_post(self, body: dict) -> dict:
        """``POST /api/council`` ``{"group", "action", ...}``:

        - ``preview`` with ``body``: the draft's manifest in plain fields and words, and
          ``ok``/``why`` - whether your copy would count - without posting anything;
        - ``sign`` with ``body`` (the manifest's body, from a draft) and optionally
          ``also`` (``[{"group", "body"}]``, the room and other groups of the draft):
          post your copy, after the checks that say why it would not count;
        - ``admit`` and ``renounce`` (the founder), ``resign`` (a member), ``sponsor``
          and ``unsponsor`` (a full member) with ``key``; ``object`` with ``key`` (a
          shadow's or member's key, or a proposal's id) and ``reason``, ``withdraw`` to
          take an objection to a proposal back.

        Answers ``{"posted", "text"}`` - the text for people - and the council as
        ``GET`` does (``council``)."""
        s = self._ready()
        gid = str(body.get("group", ""))
        action = str(body.get("action", ""))
        if action not in ACTIONS:
            raise SessionError(f"action is one of {', '.join(ACTIONS)}")
        if action == "preview":                          # a draft, before you sign it
            from ....core.council import CouncilManifest
            text_body = str(body.get("body", ""))
            try:
                m = CouncilManifest.from_body(gid, text_body)
            except Exception as exc:  # noqa: BLE001  - said in plain words
                raise SessionError(f"not a council manifest: {exc}") from exc
            me = s.identity().public_key
            shown = in_words(council_fields(m, me), m, me, s)
            try:
                await s.council_check(gid, text_body)
                why = ""
            except SessionError as exc:
                why = str(exc)
            return {"posted": None, "council": shown, "ok": not why, "why": why,
                    "text": "Read it before you sign: your copy counts towards it." if not why
                            else f"Signing would not count: {why}."}
        if action == "sign":
            text_body = str(body.get("body", ""))
            if not text_body:
                raise SessionError("sign needs the manifest's body")
            await s.council_check(gid, text_body)
            for x in body.get("also") or []:            # the room (UN-RFC 0054 section 21)
                await s.council_sign(str(x["group"]), str(x["body"]))
            mid = await s.council_sign(gid, text_body)
            text = "Your copy is posted. The council counts once every member has posted it."
        else:
            key = str(body["key"]).strip() if body.get("key") else None
            mid = await s.council_act(gid, action, key, str(body.get("reason", "")),
                                      bool(body.get("withdraw")))
            text = _DONE[action].format(key=key or "")
        try:
            now = await self.council(gid)
        except (NotFound, SessionError):
            now = None
        return {"posted": mid, "text": text, "council": now}
