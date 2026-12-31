"""Session: council groups (UN-RFC 0054 Part I) from the client's side.

A client does not take a council manifest on a node's word: it reads every member's
copy from the group and counts the chain itself (``core.council``), as nodes do.

Belongs here: reading the copies and counting the chain, the current manifest of a
council group, making a genesis for a new council, and posting one's own copy of a
council manifest (signing) - with the checks that tell a person, before they sign,
why it would not count.

Not here: the rules (``core/council.py``), carrying council groups (the node).

Part of ``Session`` (see __init__.py)."""

from __future__ import annotations

from . import *  # noqa: F403  - the shared names: SessionError, Message, ...
from ...core import council as cn
from ...core.encoding import b64
from ...core.groups import parse_key_update


async def council_copies_on(c: Client, group_id: str) -> list[tuple[bytes, str, bytes]]:
    """(author, body, raw) of every valid council manifest copy the node ``c`` holds for
    ``group_id``. Each is a signed article, checked here; nothing else is trusted. Also
    for programs without a session (a stick's updater, a server's)."""
    return await CouncilMixin._council_copies_on(None, c, group_id)


class CouncilMixin:
    async def _council_copies_on(self, c: Client, group_id: str) -> list[tuple[bytes, str, bytes]]:
        """(author, body, raw) of every valid council manifest copy the node holds for
        ``group_id``. Each is a signed article, checked here; nothing else is trusted."""
        try:
            _, low, high = await c.group(group_id)
        except NNTPError:
            return []
        if high < low:
            return []
        out = []
        numbers = [number for number, _, value in
                   (line.partition(" ") for line in
                    await c.multiline(f"HDR Control {low}-{high}", 225))
                   if value.strip().lower() == "manifest"]
        for got in await c.articles(numbers):                # pipelined (#916)
            if got is None:
                continue
            try:
                raw = strip_reader_headers(got)
                art = Article.from_bytes(raw)
                validate_structure(art, raw_size=len(raw))
            except (ArticleError, NNTPError, ValueError, TypeError):
                continue
            if art.group == group_id and cn.is_council_manifest(art):
                out.append((art.author_key, art.body, raw))
        return out

    async def _council_current_on(self, c: Client, group_id: str):
        """The current manifest of a council group, counted from the node's copies,
        as a ``Manifest``; None when nothing counts."""
        from ...core.groups import Manifest
        copies = await self._council_copies_on(c, group_id)
        chain = cn.count_chain(group_id, [(a, b) for a, b, _ in copies])
        if chain.current is None:
            return None
        for author, body, raw in copies:
            if author in chain.signers[-1] and body.rstrip("\n").rstrip("\r") == chain.current.body:
                return Manifest.from_article(Article.from_bytes(raw), council_ok=True)
        return None

    async def council_copies(self, group_id: str, node: str | None = None) -> list[tuple[bytes, str]]:
        """(author, body) of every council manifest copy a node holds for the group - for a
        group read wide (``read_wide``, #840) and no ``node`` given, every copy any of
        that many nodes holds, so that no one node can hide a copy."""
        async def run(c: Client):
            return [(a, b) for a, b, _ in await self._council_copies_on(c, group_id)]
        want = self._wide_groups().get(group_id) if node is None else None
        if not want or len(self.nodes) < 2:
            return await self._call(run, node or self.node_for(group_id))
        out, read, first_error = [], 0, None
        for address in self.wide_order(group_id):
            if read >= want:
                break
            try:
                got = await self._call(run, address)
            except (SessionError, OSError, ConnectionError, asyncio.IncompleteReadError) as exc:
                first_error = first_error or exc
                continue
            read += 1
            out += [x for x in got if x not in out]
        if not read and first_error is not None:
            raise first_error
        return out

    async def council_chain(self, group_id: str, node: str | None = None) -> cn.Chain:
        """The council group's chain, counted here from the copies (UN-RFC 0054, 5).
        For a group the vault knows, the current manifest is kept as its manifest, so
        that it is known offline - which groups the council keeps (#928, #930), its
        title - as an owner's manifest is."""
        chain = cn.count_chain(group_id, await self.council_copies(group_id, node))
        cur = chain.current
        entry = self.data.get("groups", {}).get(group_id)
        if cur is not None and entry is not None:
            old = entry.get("manifest") or {}
            if int(old.get("serial", 0)) < cur.seq or not isinstance(old.get("council"), dict):
                entry["manifest"] = dict(cur.data)
                entry["type"] = cur.type
                self.save()
        return chain

    # --- a new council ---
    @staticmethod
    def council_genesis(name: str, gtype: str, members: list[str], *,
                        fields: dict | None = None, min_level: int | None = None,
                        sponsors: int | None = None, date: datetime | None = None,
                        founding_years: int | None = None, founding_size: int = 9,
                        founder: str | None = None, room: str | None = None) -> tuple[str, str]:
        """(group ID, body) of a new council's genesis: ``members`` as key texts, all
        full, joined on ``date`` (today, 00:00 UTC, by default). Nothing is posted:
        every member posts the same body with ``council_sign``. ``founding_years``: a
        founding period (UN-RFC 0054 section 19) of that many years, at most 3, whose
        founder is ``founder`` - the first member by default. ``room``: the Group ID of
        the council's closed room (UN-RFC 0054 section 21), founded by the same members."""
        keys = []
        for k in members:
            pk = crypto.key_from_text(k)
            if pk not in keys:
                keys.append(pk)
        if len(keys) < cn.MIN_FULL:
            raise SessionError("a council needs at least 2 members")
        if gtype not in cn.COUNCIL_TYPES:
            raise SessionError("a council group is open or a channel")
        day = (date or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0)
        founding = None
        if founding_years:
            if not 0 < founding_years <= 3:
                raise SessionError("a founding period lasts 1 to 3 years")
            try:
                until = day.replace(year=day.year + founding_years)
            except ValueError:                         # 29 February
                until = day.replace(year=day.year + founding_years, day=28)
            founding = cn.Founding(crypto.key_from_text(founder) if founder else keys[0],
                                   until, founding_size)
            if founding.founder not in keys:      # so that nodes take its ``admit`` (19)
                fields = dict(fields or {})
                fields["posters"] = sorted({*fields.get("posters", []),
                                            crypto.key_to_text(founding.founder)})
        body = cn.council_body(name, gtype, seq=1, date=day,
                               members=[cn.Member(k, day, True) for k in keys],
                               min_level=min_level, sponsors=sponsors, founding=founding,
                               room=room, fields=fields)
        return cn.make_council_group_id(name, body), body

    async def council_check(self, group_id: str, body: str, node: str | None = None) -> tuple[cn.CouncilManifest, cn.Chain]:
        """Why ``body`` would not count if this identity signed it - raised as a
        SessionError in plain words - or the manifest and the chain it would join."""
        try:
            m = cn.CouncilManifest.from_body(group_id, body)
        except ArticleError as exc:
            raise SessionError(f"not a council manifest: {exc}") from exc
        me = self.identity().public_key
        if m.seq == 1:
            if cn.council_fingerprint(m.body) != split_group_id(group_id)[1]:
                raise SessionError("this genesis does not belong to that group")
            if me not in m.keys:
                raise SessionError("you are not one of its members")
            return m, cn.Chain(group_id)
        chain = await self.council_chain(group_id, node)
        cur = chain.current
        if chain.disputed:
            raise SessionError("this council's chain is disputed: nothing new counts")
        if cur is None or m.seq != cur.seq + 1 or m.prev != cur.hash:
            raise SessionError("it does not follow the council's current manifest")
        if me not in cur.full:
            raise SessionError("only full members' copies count")
        why = cn.change_ok(cur, m, chain.last_admission)
        if why:
            raise SessionError(f"it would not count: {why}")
        return m, chain

    async def council_sign(self, group_id: str, body: str, node: str | None = None) -> str:
        """Post this identity's own copy of a council manifest. Returns its Message-ID."""
        await self.council_check(group_id, body, node)
        art = new_article(group_id, None, body.rstrip("\n").rstrip("\r"),
                          extra=[("Control", "manifest"), ("Content-Type", "application/json")])
        return await self.post_article(art, node, sign_with=self.identity())

    # --- what members, the founder and anybody post (UN-RFC 0054 sections 11.1, 13.1, 19, 20)
    COUNCIL_ACTS = {"admit": "council", "renounce": "council", "resign": "council",
                    "sponsor": "claims", "unsponsor": "claims", "object": "claims"}

    async def council_act(self, group_id: str, act: str, key: str | None = None,
                          reason: str = "", withdraw: bool = False) -> str:
        """Post one of the articles a council's replicas read: the founder's ``admit
        <key>`` or ``renounce``, a member's ``resign`` (in the council group), a full
        member's ``sponsor``/``unsponsor <key>``, or anybody's ``object <key>`` with a
        reason (in its claims group, or the council group if it has none). Checks
        first that this identity may, and says why not in plain words."""
        if act not in self.COUNCIL_ACTS:
            raise SessionError(f"unknown council act {act!r}")
        chain = await self.council_chain(group_id)
        cur = chain.current
        if cur is None:
            raise SessionError("that council does not count yet")
        me = self.identity().public_key
        if act in ("admit", "renounce"):
            if cur.founding is None or cur.founding.founder != me:
                raise SessionError("only the council's founder can do that")
            if cur.founding.renounced:
                raise SessionError("the founding period was renounced")
        if act == "resign" and cur.member(me) is None:
            raise SessionError("you are not a member of this council")
        if act in ("sponsor", "unsponsor") and me not in cur.full:
            raise SessionError("only full members sponsor")
        if act == "object" and key and not key.startswith("ed25519:"):
            return await self._object_to_proposal(cur, key, reason, withdraw)
        if act in ("admit", "sponsor", "unsponsor", "object"):
            if not key:
                raise SessionError(f"{act} needs the key it is about")
            crypto.key_from_text(key)
        where = group_id
        if self.COUNCIL_ACTS[act] == "claims":
            where = cur.data.get("claims") or group_id
        subject = f"{act} {key}" if key else act
        if act == "object":
            if not reason.strip():
                raise SessionError("say why you object: replicas show it to the operators")
            return await self.post(where, subject, reason.strip() + "\n")
        from ...core.groups import canonical_json
        body = "{}\n" if act in ("admit", "renounce", "resign") else \
            canonical_json({"sponsor": key, "v": 1}) + "\n"
        return await self.post(where, subject, body, content_type="application/json")

    # --- proposals and hearings (UN-RFC 0061) ---
    async def _object_to_proposal(self, cur, proposal: str, reason: str, withdraw: bool) -> str:
        """Object to a proposal in the council's proposals group (UN-RFC 0061 section 6),
        or take the objection back. It counts if your key is ripened to the council's
        ``min_level``; it is public."""
        from ...core import proposals as pr
        where = cur.data.get("proposals")
        if not where:
            raise SessionError("this council has no proposals group")
        try:
            body = pr.objection_body(proposal, reason.strip(), withdrawn=withdraw)
        except pr.ProposalProblem as exc:
            raise SessionError(str(exc)) from exc
        return await self.post(where, f"{pr.OBJECTION} {proposal}", body,
                               content_type="application/json")

    @staticmethod
    def _levels(msgs) -> dict[str, int | None]:
        """Each author's ripening level, as its ``Key-Ripening`` header shows it (UN-RFC
        0025 section 3.4) - what a node checked when it took the article."""
        level: dict[str, int | None] = {}
        for m in msgs:
            try:
                header = Article.from_bytes(m.raw).get("Key-Ripening") if m.raw else None
                level[m.author_key] = rp.level(rp.parse_header(header)[0]) if header else None
            except (ArticleError, rp.RipeningError, ValueError, TypeError):
                level.setdefault(m.author_key, None)
        return level

    async def council_hearings(self, group_id: str, now: datetime | None = None) -> list[dict]:
        """The council's proposals that count, with their state and objections so far
        (UN-RFC 0061 sections 4-7), newest last. Objectors' levels are read from their
        ``Key-Ripening`` headers, as a node checked them; the replicas check the chains."""
        from ...core import proposals as pr
        chain = await self.council_chain(group_id)
        cur = chain.current
        if cur is None or not cur.data.get("proposals"):
            return []
        msgs = await self.fetch_group(cur.data["proposals"])
        talk = await self.fetch_group(cur.data["talk"]) if cur.data.get("talk") else []

        def items(ms):
            return [pr.Item(m.message_id, m.subject or "", m.author_key, m.date, m.body)
                    for m in ms if m.readable and m.author_key and m.date]
        props = items(msgs)
        level = self._levels(msgs)
        now = now or datetime.now(timezone.utc)
        me = self.identity().key_text
        out = []
        for h in pr.hearings(chain, props, items(talk)):
            o = pr.outcome(h, props, level, cur.min_level, now)
            until = min(now, o.closes)
            counted = pr.count_objections(h, props, level, cur.min_level, until)
            every = pr.count_objections(h, props, level, -1, until)   # unripened keys too
            dates = {i.author: i.date for i in props
                     if i.subject == f"{pr.OBJECTION} {h.proposal.id}"}
            out.append({"id": h.proposal.id, "kind": h.proposal.kind, "change": h.proposal.change,
                        "seq": h.proposal.seq,
                        "reason": h.proposal.reason, "urgent": h.proposal.urgent,
                        "state": o.state, "objections": o.objections, "active": o.active,
                        "closes": o.closes, "applies": o.applies,
                        # every objection standing, and whether its key is ripened
                        # enough to count (UN-RFC 0061 section 6), oldest first
                        "objectors": [{"key": k, "reason": r, "date": dates.get(k),
                                       "counts": k in counted}
                                      for k, r in sorted(every.items(),
                                                         key=lambda kv: dates.get(kv[0]) or now)],
                        "you_objected": me in every})
        return out

    # --- which councils, and their log (UN-RFC 0061 section 8, #928) ---
    def known_councils(self) -> list[str]:
        """The councils this client relies on - the project's - and every other council
        group whose manifest it holds, the project's first. The groups a council keeps
        (its claims, proposals, lists, talk, room ...) are council groups too, but not
        councils of their own."""
        from ...known_nodes import LISTS_COUNCIL, NAMES_COUNCIL
        groups = self.data.get("groups", {})
        manifests = {gid: (e or {}).get("manifest") or {} for gid, e in groups.items()}
        councils = [g for g, m in manifests.items() if isinstance(m.get("council"), dict)]
        kept: set[str] = set()
        for g in councils:
            m = manifests[g]
            kept |= {m[f] for f in (*self.COUNCIL_MACHINE_FIELDS, "talk", "room")
                     if isinstance(m.get(f), str)}
            for f in self.COUNCIL_MACHINE_MAPS:
                if isinstance(m.get(f), dict):
                    kept |= {v for v in m[f].values() if isinstance(v, str)}
        out = [NAMES_COUNCIL, LISTS_COUNCIL]
        return out + sorted(g for g in councils if g not in kept and g not in out)

    async def council_log(self, group_id: str, chain: cn.Chain | None = None) -> list[dict]:
        """The council's log as a person reads it, newest first: each entry once, in a
        sentence, with the members whose replicas posted it (``core.council_words``)."""
        from ...core import council_words as cw
        chain = chain or await self.council_chain(group_id)
        cur = chain.current
        if cur is None or not cur.data.get("log"):
            return []
        posts = [m for m in await self.fetch_group(cur.data["log"])
                 if m.readable and m.author_key and m.date]
        members = {crypto.key_to_text(x.key) for m in chain.counted for x in m.members}
        changes = {h["id"]: cw.change_text(h["change"], cw.proposed_on(chain, h["seq"]))
                   for h in await self.council_hearings(group_id)}
        who = cw.member_name(cur, self.identity().public_key, self.contact_name)
        return cw.log_entries(posts, members, chain, changes, who)

    # --- measurements and candidates (UN-RFC 0020 section 7, 0054 sections 10-13) ---
    async def council_reports(self, group_id: str, days: int = 7) -> list[dict]:
        """A list council's daily measurements, newest day first, in people's words
        (``core.council_words.reports_by_day``). Only the members' reports count."""
        from ...core import council_words as cw
        from ...core import lists as ls
        chain = await self.council_chain(group_id)
        cur = chain.current
        if cur is None or not cur.data.get("reports"):
            return []
        members = {crypto.key_to_text(k) for k in cur.keys}
        reports = []
        for m in await self.fetch_group(cur.data["reports"]):
            if not (m.readable and m.author_key in members and m.date
                    and (m.subject or "").startswith(ls.REPORT_PREFIX)):
                continue
            try:
                reports.append(ls.parse_report(m.body, key=m.author_key, date=m.date,
                                               message_id=m.message_id))
            except ls.ListProblem:
                continue
        who = cw.member_name(cur, self.identity().public_key, self.contact_name)
        return cw.reports_by_day(reports, who, days)

    async def council_candidates(self, group_id: str, now: datetime | None = None) -> dict:
        """Who wants to join, as a person sees it: every shadow reporting in the claims
        group, or one the founder asked to admit or a member sponsored, with how far it
        is, its key's level, its sponsors and the objections to it (UN-RFC 0054 sections
        10, 11, 13.1, 19); and the objections to members. The replicas alone judge
        whether a shadow agrees with the council: that is not shown here."""
        from ... import names as nm
        from ...core import council_words as cw
        from ...replica import rules
        chain = await self.council_chain(group_id)
        cur = chain.current
        out: dict = {"candidates": [], "members": {}}
        if cur is None or not cur.data.get("claims"):
            return out
        now = now or datetime.now(timezone.utc)
        msgs = [m for m in await self.fetch_group(cur.data["claims"])
                if m.readable and m.author_key and m.date]
        posts = [nm.Post(m.message_id, m.subject or "", m.author_key, m.date, m.body) for m in msgs]
        council = [nm.Post(m.message_id, m.subject or "", m.author_key, m.date, m.body)
                   for m in await self.fetch_group(group_id)
                   if m.readable and m.author_key and m.date]
        members = {crypto.key_to_text(k) for k in cur.keys}
        full = {crypto.key_to_text(k) for k in cur.full}
        founder = crypto.key_to_text(cur.founding.founder) if cur.founding else None
        _, _, admits, _ = rules.council_acts(council, members, founder)
        asked = {k for _, k in admits}
        level = self._levels(msgs)
        shadows = rules.reports_by_key(posts)
        sponsors = rules.sponsorships(posts, members, full)
        objections: dict[str, list[dict]] = {}
        for author, key, when, reason in rules.objections(posts):
            objections.setdefault(key, []).append({"key": author, "reason": reason, "date": when})
        window = rules.window(rules.day_of(now))
        who = cw.member_name(cur, self.identity().public_key, self.contact_name)
        lasts = cur.founding_lasts(now)
        keys = (set(shadows) | asked | set(sponsors)) - members
        first = {k: min(shadows[k]) if shadows.get(k) else now for k in keys}
        for key in sorted(keys, key=lambda k: (first[k], k)):
            c = {"key": key, "name": who(key),
                 "reported": sum(d in shadows.get(key, {}) for d in window),
                 "window": rules.WINDOW, "need": rules.NEED, "level": level.get(key),
                 "sponsors": sorted(sponsors.get(key, ())), "founder_asked": key in asked,
                 "objections": [{**o, "name": who(o["key"])} for o in objections.get(key, [])]}
            c["text"] = cw.candidate_text(c, cur.min_level, cur.sponsors, who, lasts)
            c["sponsor_names"] = [who(k) for k in c["sponsors"]]
            out["candidates"].append(c)
        out["members"] = {k: [{**o, "name": who(o["key"])} for o in objections[k]]
                          for k in members if k in objections}
        return out

    async def council_claims(self, group_id: str, days: int = 30,
                             now: datetime | None = None) -> list[dict]:
        """The public claims of the last ``days`` days in the council's claims group,
        newest first, in people's words: names for a registrar (UN-RFC 0054 section 8),
        top-level hierarchies for a list council (UN-RFC 0020 section 5.2), each with
        its state - hidden, lapsed, waiting, given (a certificate by a member came) or
        answered privately."""
        from datetime import timedelta
        from ... import names as nm
        from ...core import council_words as cw
        from ...core import hierarchy_claims as hc
        chain = await self.council_chain(group_id)
        cur = chain.current
        if cur is None or not cur.data.get("claims"):
            return []
        now = now or datetime.now(timezone.utc)
        hierarchy = bool(cur.data.get("lists"))
        posts = [nm.Post(m.message_id, m.subject or "", m.author_key, m.date, m.body)
                 for m in await self.fetch_group(cur.data["claims"])
                 if m.readable and m.author_key and m.date]
        claims = hc.read_claims(posts) if hierarchy else nm.read_public_claims(posts)
        members = {crypto.key_to_text(k) for m in chain.counted for k in m.keys}
        certs: dict[str, nm.Certificate] = {}
        if not hierarchy:
            for m in await self.fetch_group(group_id):
                if not (m.readable and m.author_key in members and m.body.lstrip().startswith("{")):
                    continue
                try:
                    c = nm.parse_certificate(m.body)
                except (nm.NameProblem, ValueError, TypeError, KeyError):
                    continue
                if c.claim and c.registrar in members:
                    certs.setdefault(c.claim, c)
        who = cw.member_name(cur, self.identity().public_key, self.contact_name)
        parse = hc.parse_claim if hierarchy else nm.parse_claim
        out = []
        for c in claims:
            if c.date < now - timedelta(days=days):
                continue
            body = None
            if c.claim_body:
                try:
                    body = parse(c.claim_body)
                except nm.NameProblem:
                    continue
            cert = certs.get(c.id)
            if c.revealed is None:
                state = "lapsed" if nm.lapsed(c, now) else "hidden"
            elif cert is not None:
                state = "given"
            elif not hierarchy and now >= c.date + nm.REVEAL_WITHIN + timedelta(days=1):
                state = "answered"
            else:
                state = "waiting"
            out.append({"id": c.id, "date": c.date, "state": state, "sender": c.sender,
                        "action": body.get("action") if body else None,
                        "name": body.get("name") if body else None,
                        "expires": cert.expires if cert else None,
                        "text": cw.claim_text(state, body, c.sender, who, hierarchy=hierarchy,
                                              expires=cert.expires if cert else None)})
        return out[::-1]

    # --- the council's room (UN-RFC 0054 section 21) ---
    async def council_room_keys(self, room: str, node: str | None = None) -> list[dict]:
        """Every key update and grant a node holds for a council's room, oldest first:
        ``{"kind", "epoch", "author", "tags", "closes", "date"}`` - ``tags`` the
        envelope tags, which say whose key it was sealed to (UN-RFC 0004 section 6).
        The node has checked that a full member signed each."""
        async def run(c: Client):
            try:
                _, low, high = await c.group(room)
            except NNTPError:
                return []
            if high < low:
                return []
            out = []
            wanted = []
            for line in await c.multiline(f"HDR Control {low}-{high}", 225):
                number, _, value = line.partition(" ")
                parts = value.split()
                if parts and parts[0] in ("key-update", "key-grant"):
                    wanted.append((number, parts))
            got = await c.articles([number for number, _ in wanted])   # pipelined (#916)
            for (number, parts), fetched in zip(wanted, got):
                if fetched is None:
                    continue
                try:
                    raw = strip_reader_headers(fetched)
                    art = Article.from_bytes(raw)
                    epoch, member_key, envelopes = parse_key_update(art)
                    closes = json.loads(art.body).get("closes_previous") is True
                    date = parse_date(art["Date"])
                except (ArticleError, NNTPError, ValueError, TypeError, KeyError):
                    continue
                out.append({"kind": parts[0], "epoch": epoch,
                            "author": crypto.key_to_text(art.author_key),
                            "tags": set(envelopes), "closes": closes, "date": date})
            return sorted(out, key=lambda x: (x["date"], x["epoch"]))
        return await self._call(run, node or self.node_for(room))

    async def council_room_issue(self, room: str, epoch: int, members: list[bytes], *,
                                 secret: bytes | None = None, closes_previous: bool = False) -> str:
        """As a full member: seal the room's key for ``members``. Without ``secret``, a
        new epoch (``key-update``, with a fresh key) - else a ``key-grant`` of that
        epoch's key. Keeps the key here as for any closed group."""
        from ...core.groups import envelope_tag
        me = self.identity()
        keys = crypto.GroupKeys(secret) if secret else crypto.GroupKeys.generate()
        sealed = list(dict.fromkeys([me.public_key, *members]))
        data: dict = {"v": 1, "epoch": epoch,
                      "envelopes": {envelope_tag(room, epoch, pk): b64(crypto.seal_to(pk, keys.secret))
                                    for pk in sealed}}
        kind = "key-grant" if secret else "key-update"
        if not secret:
            data["member_key"] = keys.member.key_text
            if closes_previous:
                data["closes_previous"] = True
        from ...core.groups import canonical_json
        art = new_article(room, None, canonical_json(data),
                          extra=[("Control", f"{kind} {epoch}"), ("Content-Type", "application/json")])
        mid = await self.post_article(art, sign_with=me)
        entry = self.group_entry(room)
        entry["type"] = "closed"
        entry.setdefault("keys", {})[str(epoch)] = keys.secret.hex()
        self.save()
        return mid
