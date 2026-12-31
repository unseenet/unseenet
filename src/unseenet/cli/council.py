"""`unseenet council`: council groups (UN-RFC 0054) from the command line.

Belongs here: making a new council's genesis as a draft file to hand to the other
members (``create``), posting one's own copy of a draft after seeing in plain words
what it says (``sign``), and showing a council - its members, and while the genesis
does not count yet, who has still to sign (``show``). All through ``Session``
(``client/session/council.py``).

Part of ``unseenet.cli`` (see __init__.py)."""

from __future__ import annotations

from . import *  # noqa: F403  - the shared names, as when this was one file
from .. import cli as _c   # noqa: F401  names tests patch on the module, read at call time


def council_parsers(sub) -> None:
    """The parser of ``unseenet council``."""
    s = sub.add_parser("council", help="councils: groups owned by several keys together "
                                       "(UN-RFC 0054)")
    t = s.add_subparsers(dest="what")
    p = t.add_parser("create", help="a new council: write its genesis to a draft file that "
                                    "every member signs")
    p.add_argument("name", help="the group's name, e.g. dk.lists")
    p.add_argument("--member", action="append", default=[], metavar="KEY",
                   help="another member's key (repeat); you are a member too")
    p.add_argument("--type", choices=("channel", "open"), default="channel",
                   help="channel: only members post (default); open: anybody")
    p.add_argument("--title", default="")
    p.add_argument("--description", default="")
    p.add_argument("--min-pow", type=int, default=None, help="postage to post in it")
    p.add_argument("--retention-days", type=int, default=None)
    p.add_argument("--min-level", type=int, default=None,
                   help="ripening level a newcomer's key needs (default 4)")
    p.add_argument("--sponsors", type=int, default=None,
                   help="full members who must sponsor a newcomer (default 0)")
    p.add_argument("--founding", type=int, default=None, metavar="YEARS",
                   help="a founding period of up to 3 years in which you, as founder, can "
                        "admit members faster (UN-RFC 0054 section 19)")
    p.add_argument("--founding-size", type=int, default=9,
                   help="... ending early once the council has this many full members (default 9)")
    p.add_argument("--room", action="store_true",
                   help="also a closed room for the members, whose key the replicas hand on "
                        "(UN-RFC 0054 section 21)")
    p.add_argument("--groups", action="store_true",
                   help="also the council's proposals, talk and log groups (UN-RFC 0061)")
    p.add_argument("--founder", default=None, metavar="KEY",
                   help="the founder's key, if not the first member (UN-RFC 0054 section 19)")
    p.add_argument("--without-me", action="store_true",
                   help="you write the draft but are not a member (the members are --member)")
    p.add_argument("--claims", action="store_true",
                   help="also its claims group, for a council registrar (UN-RFC 0054 section 8)")
    p.add_argument("--lists", default=None, metavar="KINDS",
                   help="a list council (UN-RFC 0020): the lists it keeps, e.g. nodes or "
                        "nodes,root; also makes its reports and claims groups")
    p.add_argument("--import", dest="import_file", default=None, metavar="FILE",
                   help="with --lists: the node list it starts from (a nodes.json), posted "
                        "in the council group by every member (UN-RFC 0020 section 9)")
    p.add_argument("--out", default=None, help="the draft file (default: <name>.council.json)")
    p.add_argument("--sign", action="store_true", help="also post your own copy now")
    p = t.add_parser("add-list", help="a list council keeps one more list (UN-RFC 0020): the "
                                      "draft of its group and the change to propose")
    p.add_argument("council", help="the list council, e.g. unseenet.lists@<fp>")
    p.add_argument("kind", choices=("root", "entrances", "scribes", "sources"))
    p.add_argument("--import", dest="import_file", default=None, metavar="FILE",
                   help="the list it starts from (for root: a hierarchies.json; for sources: "
                        "{\"files\": [...], \"index\": [...]}, by default the built-in ones)")
    p.add_argument("--out", default=None, help="the draft file (default: <name>.council.json)")
    p = t.add_parser("add-directory", help="a list council keeps an open directory, where "
                                           "gateways announce themselves (UN-RFC 0038 6.1): "
                                           "the draft of its group and the change to propose")
    p.add_argument("council", help="the list council, e.g. unseenet.lists@<fp>")
    p.add_argument("kind", choices=("gateways",))
    p.add_argument("--out", default=None, help="the draft file (default: <name>.council.json)")
    p = t.add_parser("announce-entrance",
                     help="announce a web entrance to a list council, signed with this "
                          "identity's key, which the entrance names (UN-RFC 0020 section 5.1)")
    p.add_argument("council", help="the list council, e.g. unseenet.lists@<fp>")
    p.add_argument("--onion", default=None, help="the entrance's onion address")
    p.add_argument("--url", default=None, help="its open-web address, https://host/")
    p.add_argument("--publisher", default=None,
                   help="the releases channel whose web client it serves "
                        "(default: the project's, unseenet.releases)")
    p.add_argument("--name", default=None, help="a short label, at most 64 characters")
    p.add_argument("--operator", default=None, help="your name or identity key")
    p.add_argument("--contact", default=None, help="how to reach you, at most 120 characters")
    p.add_argument("--description", default=None, help="at most 200 characters, shown to users")
    p = t.add_parser("sign", help="post your own copy of a council draft, after seeing it")
    p.add_argument("draft", help="the draft file you were given")
    p.add_argument("--yes", action="store_true", help="do not ask")
    p = t.add_parser("show", help="a council's members, and who still has to sign")
    p.add_argument("group")
    p = t.add_parser("hearings", help="a council's proposals and their hearings (UN-RFC 0061)")
    p.add_argument("group")
    for act, helptext in (
            ("admit", "as founder: ask the replicas to admit a shadow faster (UN-RFC 0054, 19)"),
            ("renounce", "as founder: give up the founding period for good"),
            ("resign", "as a member: step down (UN-RFC 0054 section 20)"),
            ("sponsor", "as a full member: sponsor a shadow (UN-RFC 0054 section 11.1)"),
            ("unsponsor", "as a full member: take a sponsorship back"),
            ("object", "object to a shadow or a member (a key), or to a proposal (its id), "
                       "with a reason (UN-RFC 0054 13.1, 0061 6)")):
        p = t.add_parser(act, help=helptext)
        p.add_argument("group")
        if act in ("admit", "sponsor", "unsponsor", "object"):
            p.add_argument("key")
        if act == "object":
            p.add_argument("reason", nargs="?", default="",
                           help="why - everybody sees it (needed for a key)")
            p.add_argument("--withdraw", action="store_true",
                           help="take an objection to a proposal back")
        p.add_argument("--yes", action="store_true", help="do not ask")


def _short(key: bytes) -> str:
    return crypto.key_to_text(key)


def _describe(m, me: bytes) -> list[str]:
    """A council manifest in plain words, for a person about to sign it."""
    kind = "only members post" if m.type == "channel" else "anybody may post"
    lines = [f"Group      {m.group_id}",
             f"Manifest   number {m.seq}, dated {m.date:%Y-%m-%d}",
             f"Kind       {m.type} ({kind})"]
    if m.data.get("title"):
        lines.append(f"Title      {m.data['title']}")
    lines.append(f"Members    {len(m.members)} ({len(m.full)} full)")
    for x in m.members:
        tag = (" (you)" if x.key == me else "") + (" (admitted by the founder)" if x.by else "")
        lines.append(f"  {'full     ' if x.full else 'probation'}  {_short(x.key)}{tag}")
    f = m.founding
    if f is not None:
        who = _short(f.founder) + (" (you)" if f.founder == me else "")
        if f.renounced:
            lines.append(f"Founding   renounced; the founder was {who}")
        elif m.founding_lasts(m.date):
            lines.append(f"Founding   until {f.until:%Y-%m-%d} at the latest, or {f.size} full "
                         f"members; founder: {who}")
        else:
            lines.append(f"Founding   over; the founder was {who}")
    lines.append(f"Newcomers  key ripened to level {m.min_level}; {m.sponsors} sponsor(s); "
                 f"at most {m.max_probation} on probation at a time")
    return lines


async def _post_once_counting(s, gid: str, draft: dict) -> bool:
    """Post a draft's ``posts`` (a list council's import) once the council counts - the
    group exists only then. One member's copy is enough; the replicas' outboxes try again
    until theirs is in. True when posted now."""
    if not draft.get("posts") or (await s.council_chain(gid)).current is None:
        return False
    for x in draft["posts"]:
        await s.post(x["group"], x["subject"], x["body"])
    return True


async def c_council(app: App, args) -> None:
    """``unseenet council create|sign|show``: see ``unseenet council -h``."""
    from ..client.session import SessionError
    from ..core.council import CouncilManifest
    s = _session(app, args)
    what = getattr(args, "what", None) or "show"
    try:
        if what == "create":
            me = s.identity()
            fields = {k: v for k, v in (("title", args.title), ("description", args.description),
                                        ("min_pow", args.min_pow),
                                        ("retention_days", args.retention_days)) if v}
            common = dict(min_level=args.min_level, sponsors=args.sponsors,
                          founding_years=getattr(args, "founding", None),
                          founding_size=getattr(args, "founding_size", 9),
                          founder=getattr(args, "founder", None))
            members = [*args.member] if getattr(args, "without_me", False) \
                else [me.key_text, *args.member]
            also, room = [], None
            if getattr(args, "room", False):
                room, room_body = s.council_genesis(f"{args.name}.room", "closed", members,
                                                    fields={"title": "The council's room"},
                                                    **common)
                also.append({"group": room, "body": room_body})
            if getattr(args, "groups", False):           # UN-RFC 0061 section 3
                for part, kind in (("proposals", "open"), ("talk", "open"), ("log", "channel")):
                    extra = {"min_pow": 24} if part == "proposals" else {}
                    g, b = s.council_genesis(f"{args.name}.{part}", kind, members,
                                             fields=extra, **common)
                    also.append({"group": g, "body": b})
                    fields[part] = g
            posts = []
            if getattr(args, "lists", None):             # UN-RFC 0020 sections 4 and 10
                from ..core import lists as ls
                kinds = [k.strip() for k in args.lists.split(",") if k.strip()]
                bad = [k for k in kinds if k not in ls.LIST_KINDS]
                if bad or not kinds:
                    raise SessionError(f"--lists takes some of {', '.join(ls.LIST_KINDS)}")
                prefix = args.name.rsplit(".", 1)[0] if "." in args.name else args.name
                lists = {}
                for kind in kinds:
                    g, b = s.council_genesis(f"{prefix}.{ls.LIST_LABELS[kind]}", "channel",
                                             members, fields={"title": f"The {kind} list"},
                                             **common)
                    also.append({"group": g, "body": b})
                    lists[kind] = g
                g, b = s.council_genesis(f"{args.name}.reports", "channel", members,
                                         fields={"title": "Measurements and canaries"}, **common)
                also.append({"group": g, "body": b})
                fields.update({"lists": lists, "reports": g})
                if "entrances" in lists:                 # section 5.1: where entrances announce
                    g, b = s.council_genesis(f"{prefix}.entrances.announce", "open", members,
                                             fields={"title": "Entrances announce themselves"},
                                             **common)
                    also.append({"group": g, "body": b})
                    fields["announce"] = {"entrances": g}
                args.claims = True                       # hierarchy claims (section 5.2)
                if getattr(args, "import_file", None):
                    body = ls.import_body({"nodes": json.loads(
                        Path(args.import_file).read_text(encoding="utf-8"))})
                    fields["import"] = ls.import_hash(body)
                    posts.append({"subject": ls.IMPORT_SUBJECT, "body": body})
            if getattr(args, "claims", False):           # UN-RFC 0054 section 8
                from ..names import CLAIM_POW
                g, b = s.council_genesis(f"{args.name}.claims", "open", members,
                                         fields={"min_pow": CLAIM_POW,
                                                 "title": "Public name claims"}, **common)
                also.append({"group": g, "body": b})
                fields["claims"] = g
            gid, body = s.council_genesis(args.name, args.type, members, fields=fields,
                                          room=room, **common)
            out = Path(args.out or f"{args.name}.council.json")
            draft = {"v": 1, "group": gid, "body": body}
            if also:
                draft["also"] = also
            if posts:                                    # in the council group, once it counts
                draft["posts"] = [{"group": gid, **x} for x in posts]
            out.write_text(json.dumps(draft, indent=2, ensure_ascii=False) + "\n",
                           encoding="utf-8")
            text = [f"Draft written to {out}.", "",
                    *_describe(CouncilManifest.from_body(gid, body), me.public_key), "",
                    "The council exists when every member has posted exactly this. Send the",
                    "file to the others; each runs:  unseenet council sign " + out.name]
            mid = None
            if args.sign and me.key_text in members:
                for x in also:
                    await s.council_sign(x["group"], x["body"])
                mid = await s.council_sign(gid, body)
                text.append("Your own copy is posted.")
                if await _post_once_counting(s, gid, draft):
                    text.append("The council counts, and its import is posted.")
            emit(args, "\n".join(text), {"group": gid, "draft": str(out), "posted": mid})
        elif what == "add-list":                         # UN-RFC 0020 sections 9, 10
            from ..core import lists as ls
            chain = await s.council_chain(args.council)
            cur = chain.current
            if cur is None:
                raise SessionError(f"{args.council} does not count (unseenet council show)")
            lc = ls.list_council(cur.data)
            if lc is None:
                raise SessionError(f"{args.council} is not a list council")
            if args.kind in lc.lists:
                raise SessionError(f"{args.council} keeps a {args.kind} list already")
            members = [crypto.key_to_text(k) for k in cur.keys]
            prefix = cur.name.rsplit(".", 1)[0] if "." in cur.name else cur.name
            name = f"{prefix}.{ls.LIST_LABELS[args.kind]}"
            g, b = s.council_genesis(name, "channel", members,
                                     fields={"title": f"The {args.kind} list"},
                                     min_level=cur.min_level)
            fields = {"lists": {**lc.lists, args.kind: g}}
            draft = {"v": 1, "group": g, "body": b}
            if args.kind == "entrances":                 # section 5.1: where entrances announce
                ag, ab = s.council_genesis(f"{prefix}.entrances.announce", "open", members,
                                           fields={"title": "Entrances announce themselves"},
                                           min_level=cur.min_level)
                draft["also"] = [{"group": ag, "body": ab}]
                fields["announce"] = {**lc.announce, "entrances": ag}
            start = (json.loads(Path(args.import_file).read_text(encoding="utf-8"))
                     if getattr(args, "import_file", None) else None)
            if args.kind == "sources":                   # section 6.8
                from .. import release_sources as rs
                from ..known_nodes import RELEASES_GROUP
                if start is None:                        # the built-in sources, as they are
                    start = {"files": list(rs.BUILT_IN.files), "index": list(rs.BUILT_IN.index)}
                try:
                    start = ls.check_sources({"files": start.get("files"),
                                              "index": start.get("index")})
                except (ls.ListProblem, AttributeError) as exc:
                    raise SessionError(f"not a list of sources: {exc}") from exc
                if not lc.publishers:                    # whose releases it says where to find
                    fields["publishers"] = [RELEASES_GROUP]
            if start is not None:
                imp = ls.import_body({args.kind: start})
                fields["imports"] = {**lc.imports, args.kind: ls.import_hash(imp)}
                draft["posts"] = [{"group": args.council, "subject": ls.IMPORT_SUBJECT,
                                   "body": imp}]
            change = {"manifest": {"fields": fields}}
            out = Path(args.out or f"{name}.council.json")
            out.write_text(json.dumps(draft, indent=2, ensure_ascii=False) + "\n",
                           encoding="utf-8")
            change_file = out.with_name(f"{name}.change.json")
            change_file.write_text(json.dumps(change, indent=2, sort_keys=True) + "\n",
                                   encoding="utf-8")
            text = [f"Draft of {g} written to {out}, and the change to {change_file}.", "",
                    "1. Each member signs the draft:  sudo unseenet-replica sign " + out.name,
                    "2. One member proposes the change, and the others second it:",
                    f"     sudo unseenet-replica propose --lists --change-file {change_file.name} "
                    f'--reason "the council keeps the {args.kind} list"',
                    "3. When the hearing has passed, the replicas keep the list."]
            emit(args, "\n".join(text), {"group": g, "draft": str(out),
                                         "change": str(change_file)})
        elif what == "add-directory":                    # UN-RFC 0038 section 6.1
            from ..core import lists as ls
            cur = (await s.council_chain(args.council)).current
            lc = ls.list_council(cur.data) if cur is not None else None
            if lc is None:
                raise SessionError(f"{args.council} is not a list council that counts")
            if args.kind in lc.announce:
                raise SessionError(f"{args.council} keeps a {args.kind} directory already")
            members = [crypto.key_to_text(k) for k in cur.keys]
            prefix = cur.name.rsplit(".", 1)[0] if "." in cur.name else cur.name
            name = f"{prefix}.{args.kind}"
            g, b = s.council_genesis(name, "open", members, min_level=cur.min_level,
                                     fields={"title": "Gateways announce themselves",
                                             "view": "data"})
            change = {"manifest": {"fields": {"announce": {**lc.announce, args.kind: g}}}}
            out = Path(args.out or f"{name}.council.json")
            out.write_text(json.dumps({"v": 1, "group": g, "body": b}, indent=2,
                                      ensure_ascii=False) + "\n", encoding="utf-8")
            change_file = out.with_name(f"{name}.change.json")
            change_file.write_text(json.dumps(change, indent=2, sort_keys=True) + "\n",
                                   encoding="utf-8")
            text = [f"Draft of {g} written to {out}, and the change to {change_file}.", "",
                    "1. Each member signs the draft:  sudo unseenet-replica sign " + out.name,
                    "2. One member proposes the change, and the others second it:",
                    f"     sudo unseenet-replica propose --lists --change-file {change_file.name} "
                    f'--reason "the council keeps the {args.kind} directory"',
                    "3. When it has passed, the project key points the old directory there:",
                    f"     python3 tools/project/move_lists.py {args.council} --list {args.kind}"]
            emit(args, "\n".join(text), {"group": g, "draft": str(out),
                                         "change": str(change_file)})
        elif what == "announce-entrance":                # UN-RFC 0020 section 5.1
            from datetime import datetime, timezone

            from ..core import entrances as en
            from ..core import lists as ls
            from ..known_nodes import RELEASES_GROUP
            cur = (await s.council_chain(args.council)).current
            lc = ls.list_council(cur.data) if cur is not None else None
            group = lc.announce.get("entrances") if lc is not None else None
            if not group:
                raise SessionError(f"{args.council} keeps no entrance list")
            name = args.name or (args.url or args.onion or "")[:64]
            try:
                body = en.make_body(args.publisher or RELEASES_GROUP,
                                    datetime.now(timezone.utc), url=args.url, onion=args.onion,
                                    name=name, operator=args.operator, contact=args.contact,
                                    description=args.description)
            except en.EntranceProblem as exc:
                raise SessionError(str(exc)) from exc
            mid = await s.post(group, en.subject(name), body, content_type="application/json")
            key = s.identity().key_text
            emit(args, "\n".join([
                f"Announced in {group} ({mid}).", "",
                "The entrance must name this key in /.well-known/unseenet-entrance:",
                f"  ENTRANCE_KEY={key}",
                "The replicas check it every day; after 14 good days in a row it is listed.",
                "Announce again within 30 days, or when anything here changes."]),
                {"group": group, "posted": mid, "key": key})
        elif what == "sign":
            draft = json.loads(Path(args.draft).read_text(encoding="utf-8"))
            gid, body = draft["group"], draft["body"]
            m, _ = await s.council_check(gid, body)
            if not args.json:
                print("\n".join(_describe(m, s.identity().public_key)))
            if not args.yes:
                if not sys.stdin.isatty():
                    sys.exit("Not signed. Add --yes to confirm when not running interactively.")
                if input("Post your copy of this? [y/N] ").strip().lower() not in ("y", "yes", "j", "ja"):
                    sys.exit("Not signed.")
            for x in draft.get("also", []):          # the room (UN-RFC 0054 section 21)
                await s.council_sign(x["group"], x["body"])
            mid = await s.council_sign(gid, body)
            await _post_once_counting(s, gid, draft)  # the import (UN-RFC 0020 section 9)
            emit(args, f"Posted your copy ({mid}). Check with: unseenet council show {gid}",
                 {"group": gid, "posted": mid})
        elif what == "show":
            copies = await s.council_copies(args.group)
            from ..core.council import count_chain
            chain = count_chain(args.group, copies)
            me = s.identity().public_key
            if chain.current is not None:
                lines = _describe(chain.current, me)
                if chain.disputed:
                    lines.append(f"DISPUTED: two different manifests number {chain.fork_seq} "
                                 "count; nothing new is applied (UN-RFC 0054 section 5).")
                emit(args, "\n".join(lines), {"group": args.group, "seq": chain.current.seq,
                                              "members": [x.as_json() for x in chain.current.members],
                                              "disputed": chain.disputed})
                return
            genesis = []
            for _, body in copies:
                try:
                    m = CouncilManifest.from_body(args.group, body)
                except Exception:  # noqa: BLE001  - not one we can show
                    continue
                if m.seq == 1:
                    genesis.append(m)
            if not genesis:
                sys.exit("No council manifest for that group on this node.")
            m = genesis[0]
            signed = {a for a, b in copies if b.rstrip("\n").rstrip("\r") == m.body}
            missing = [k for k in m.keys if k not in signed]
            lines = ["Not a council yet: the genesis counts when every member has signed.",
                     *_describe(m, me), "Still to sign:",
                     *(f"  {_short(k)}{' (you)' if k == me else ''}" for k in missing)]
            emit(args, "\n".join(lines), {"group": args.group, "seq": 0,
                                          "missing": [_short(k) for k in missing]})
        elif what == "hearings":
            from ..core import council_words as cw
            hs = await s.council_hearings(args.group)
            chain = await s.council_chain(args.group) if hs else None
            lines = [f"{h['id']}  {cw.change_text(h['change'], cw.proposed_on(chain, h['seq']))}\n"
                     f"    {cw.hearing_text(h['state'], h['objections'], h['active'], h['closes'], h['applies'], h['urgent'], h['kind'])}\n"
                     f"    Reason: {h['reason'][:200]}"
                     + "".join(f"\n    Objection by {cw.short_key(o['key'])}"
                               + ("" if o["counts"] else " (not ripened enough to count)")
                               + (f": {o['reason'][:200]}" if o["reason"] else "")
                               for o in h["objectors"])
                     for h in hs] or ["No proposals with a hearing."]
            if any(h["state"] in ("open", "extended") for h in hs):
                lines += ["", "Object with:  unseenet council object " + args.group + " <id> \"why\""]
            emit(args, "\n".join(lines), {"group": args.group, "hearings": [
                {**h, "closes": h["closes"].isoformat(),
                 "applies": h["applies"].isoformat() if h["applies"] else None,
                 "objectors": [{**o, "date": o["date"].isoformat() if o["date"] else None}
                               for o in h["objectors"]]} for h in hs]})
        elif what in ("admit", "renounce", "resign", "sponsor", "unsponsor", "object"):
            key = getattr(args, "key", None)
            plain = {"admit": f"Ask the council's replicas to admit {key}. They do it once it "
                              "has run as a shadow for 7 days, agreeing.",
                     "renounce": "Give up the founding period. This cannot be undone.",
                     "resign": "Step down from the council. The other members' replicas remove "
                               "your key. This cannot be undone.",
                     "sponsor": f"Sponsor {key}. You can sponsor one shadow in 180 days.",
                     "unsponsor": f"Take back your sponsorship of {key}.",
                     "object": (f"Object, in public, to {key}." if (key or "").startswith("ed25519:")
                                else f"{'Withdraw your objection to' if getattr(args, 'withdraw', False) else 'Object to'} "
                                     f"proposal {key}. Objections are public: anybody can see which "
                                     "key objected and why. It counts if your key is ripened to the "
                                     "council's level.")}[what]
            if not args.json:
                print(plain)
            if not getattr(args, "yes", False):
                if not sys.stdin.isatty():
                    sys.exit("Not posted. Add --yes to confirm when not running interactively.")
                if input("Post it? [y/N] ").strip().lower() not in ("y", "yes", "j", "ja"):
                    sys.exit("Not posted.")
            mid = await s.council_act(args.group, what, key, getattr(args, "reason", ""),
                                      withdraw=getattr(args, "withdraw", False))
            emit(args, f"Posted ({mid}).", {"group": args.group, "act": what, "posted": mid})
    except SessionError as exc:
        sys.exit(str(exc))


__all__ = ["c_council", "council_parsers"]
