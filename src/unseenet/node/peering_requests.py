"""Peering agreements between nodes (UN-RFC 0039, draft; #230): asking another node to
peer, and answering such a request.

After the key handshake of UN-RFC 0016 - ``282`` for a proven key that is not a peer -
``XUN-PEERING ASK`` with a canonical JSON body is answered ``284`` (accepted: both add
each other), ``285`` (left to the operator), ``484`` (declined; not again for 30 days)
or ``485`` (not taking now). ``DROP`` ends an agreement, ``STATUS`` says where a request
stands. The agreed peers live in ``peers.json`` (``node/agreed.py``), which the running
node follows.

Belongs here: the answer (``answer``), the asking side (``ask``, ``drop``), checking that
an address reaches a key, and the request body. Not here: the server's command
(``server/auth_commands.py``), whom a node asks by itself (a later step).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from ..core import crypto, transport
from ..core.groups import canonical_json, parse_canonical_json
from ..nntp import Client, NNTPError, dot_stuff
from . import agreed

log = logging.getLogger("unseenet.peering")

ACCEPTED, PENDING, DROPPED = 284, 285, 286
DECLINED, NOT_TAKING = 484, 485
MODES = ("auto", "ask", "off")
MAX_BODY = 4096
NOTE_MAX = 200
CHECK_SECONDS = 60.0


class RequestProblem(ValueError):
    pass


def request_body(address: str, carries: dict, note: str = "") -> str:
    """The body of ``XUN-PEERING ASK`` (section 4)."""
    data: dict = {"v": 1, "address": address, "carries": carries}
    if note:
        data["note"] = note[:NOTE_MAX]
    return canonical_json(data)


def parse_request(raw: bytes) -> dict:
    """A request body, checked: version 1, an address a node can reach, ``carries``."""
    if len(raw) > MAX_BODY:
        raise RequestProblem("too large")
    try:
        data = parse_canonical_json(raw.decode("utf-8").rstrip("\r\n") + "\n")
    except (UnicodeDecodeError, ValueError) as exc:
        raise RequestProblem("not canonical JSON") from exc
    if not isinstance(data, dict) or data.get("v") != 1:
        raise RequestProblem("not a version 1 request")
    try:
        transport.connect_target(str(data.get("address", "")))
    except transport.AddressProblem as exc:
        raise RequestProblem("no address a node can reach") from exc
    if not isinstance(data.get("carries"), dict):
        raise RequestProblem("carries is an object")
    note = data.get("note", "")
    if not isinstance(note, str) or len(note) > NOTE_MAX:
        raise RequestProblem(f"note is a line of at most {NOTE_MAX} characters")
    return data


async def key_at(address: str, socks_port: int | None = None,
                 timeout: float = CHECK_SECONDS) -> str | None:
    """The node key the node at ``address`` shows (UN-RFC 0016's challenge carries it),
    or None when it cannot be reached or does not say."""
    async def run() -> str | None:
        client = await Client.connect(address, socks_port)
        try:
            await client.fetch_capabilities()
            if client.capability("UNSEENET-PEERKEY") is None:
                return None
            _, text = await client.command(f"XUN-PEER {crypto.Identity.generate().key_text}",
                                           (383,))
            return text.split()[0] if text.split() else None
        finally:
            await client.quit()
    try:
        return await asyncio.wait_for(run(), timeout)
    except (OSError, ConnectionError, asyncio.TimeoutError, NNTPError, ValueError):
        return None


def _operator(node, key: str) -> str | None:
    """The operator key an announced node names (UN-RFC 0055 section 5.2), or None."""
    from .autopeers import held_announcements
    from ..core import announcements as an
    a = an.newest(held_announcements(node), datetime.now(timezone.utc)).get(key)
    return a.operator if a is not None else None


def _is_peer(node, key: str) -> bool:
    """Configured, loaded, or in peers.json and not loaded yet."""
    data = getattr(node, "data_dir", None)
    return any(p.key == key for p in node.peers()) or (
        data is not None and any(e["key"] == key for e in agreed.read(data)))


def status(node, key: str) -> tuple[int, str]:
    """Where ``key`` stands, without changing anything (``STATUS``)."""
    data = getattr(node, "data_dir", None)
    if _is_peer(node, key):
        return ACCEPTED, "accepted"
    if data is None:
        return NOT_TAKING, "not taking"
    if key in agreed.pending(data):
        return PENDING, "pending"
    d = agreed.declined(data)
    if key in d:
        return DECLINED, ("declined " + d[key].get("reason", "")).strip()
    return NOT_TAKING, "not taking"


async def answer(node, key: str, raw: bytes) -> tuple[int, str]:
    """The answer to ``XUN-PEERING ASK`` from the proven ``key`` (sections 4 and 5)."""
    data_dir = getattr(node, "data_dir", None)
    if _is_peer(node, key):
        return ACCEPTED, "accepted"                       # already: the same answer again
    if data_dir is None:
        return NOT_TAKING, "not taking: peering is not set up here"
    d = agreed.declined(data_dir)
    if key in d:
        return DECLINED, ("declined " + d[key].get("reason", "")).strip()
    mode = node.config.peering
    if mode == "off":
        return NOT_TAKING, "not taking: peering is off"
    try:
        req = parse_request(raw)
    except RequestProblem as exc:
        return 501, f"malformed request: {exc}"
    if mode == "ask":
        if key not in agreed.pending(data_dir):
            agreed.keep_pending(data_dir, key, req["address"], note=req.get("note", ""))
            log.info("peering request from %s (%s) waits for the operator", key, req["address"])
        return PENDING, "pending: the operator decides"
    from .fading import counting
    by_agreement = [e for e in agreed.read(data_dir) if e["by"] == "agreement"]
    if len(counting(node, by_agreement)) >= node.config.max_auto_peers:   # quiet ones do not (8)
        return NOT_TAKING, "not taking: no free place now"
    operator = _operator(node, key) or key        # a node naming none is its own (section 7)
    if any((_operator(node, e["key"]) or e["key"]) == operator for e in by_agreement):
        return NOT_TAKING, "not taking: already a peer of that operator"
    shown = await key_at(req["address"], getattr(node, "socks_port", None))
    if shown != key:
        return NOT_TAKING, "not taking: that address does not reach that key"
    agreed.add(data_dir, key, req["address"], by="agreement")
    log.info("peering with %s (%s), agreed", key, req["address"])
    return ACCEPTED, "accepted"


async def _session(node, address: str, key: str, socks_port: int | None) -> Client:
    """A connection to ``address`` that proved ``key`` and our own key, ready for
    ``XUN-PEERING``; raises ``PeerAuthError`` and network errors."""
    from .peering import PeerAuthError, authenticate_with_key
    client = await Client.connect(address, socks_port)
    await client.fetch_capabilities()
    if client.capability("UNSEENET-PEERING") is None:
        await client.quit()
        raise PeerAuthError("it does not take peering requests (UN-RFC 0039)")
    await authenticate_with_key(client, node.key, crypto.key_from_text(key), proven_ok=True)
    return client


async def ask(node, address: str, key: str, socks_port: int | None = None,
              note: str = "", own_address: str | None = None) -> tuple[int, str]:
    """Ask the node at ``address`` with ``key`` to peer. On ``284`` it is added to our
    agreed peers too, so both push to each other (section 4)."""
    own = own_address or getattr(node, "address", None)
    if not own:
        raise RequestProblem("this node has no address to give")
    body = request_body(own, node.carries_info(), note)
    client = await _session(node, address, key, socks_port)
    try:
        client.writer.write(b"XUN-PEERING ASK\r\n" + dot_stuff(body.encode()))
        await client.writer.drain()
        code, text = await client._response()
    finally:
        await client.quit()
    if code == ACCEPTED and getattr(node, "data_dir", None) is not None:
        agreed.add(node.data_dir, key, address, by="agreement")
    elif code == DECLINED and getattr(node, "data_dir", None) is not None:
        agreed.decline(node.data_dir, key, "they declined: " + text)
    return code, text


async def drop(node, address: str, key: str, socks_port: int | None = None) -> int | None:
    """End the agreement with ``key``: removed here at once, and told there if it answers."""
    if getattr(node, "data_dir", None) is not None:
        agreed.remove(node.data_dir, key)
    try:
        client = await _session(node, address, key, socks_port)
    except Exception:  # noqa: BLE001 - not reachable: it finds out when its push is refused
        return None
    try:
        code, _ = await client.command("XUN-PEERING DROP")
        return code
    finally:
        await client.quit()
