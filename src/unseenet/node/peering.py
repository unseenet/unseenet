"""Outgoing streaming feeds to peers (UN-RFC 0005, section 5.2)."""

from __future__ import annotations

import asyncio
import json
import time
import logging

from ..core import crypto
from ..nntp import Client, NNTPError, dot_stuff
from .server import Node, PeerConfig

log = logging.getLogger("unseenet.peering")


class PeerAuthError(Exception):
    pass


class WrongNodeError(PeerAuthError):
    """The node we reached does not have the key we configured for that peer."""

async def authenticate_with_key(client: Client, me: crypto.Identity, expected: bytes,
                                proven_ok: bool = False) -> int:
    """UN-RFC 0016: prove our node key to a peer, and check that it is the node we meant.
    Returns 281; with ``proven_ok`` also 282, a key proven to a node that does not have
    us as a peer yet (UN-RFC 0039, draft: to ask it)."""
    if client.capability("UNSEENET-PEERKEY") is None:
        raise PeerAuthError("the peer does not support key authentication (UN-RFC 0016)")
    _, text = await client.command(f"XUN-PEER {me.key_text}", (383,))
    parts = text.split()
    if len(parts) < 2:
        raise PeerAuthError("malformed challenge")
    try:
        theirs = crypto.key_from_text(parts[0])
        nonce = crypto.b64decode(parts[1])
    except Exception as exc:  # noqa: BLE001
        raise PeerAuthError("malformed challenge") from exc
    if theirs != expected:
        raise WrongNodeError(f"the node answered with key {parts[0]}, not the configured "
                            f"{crypto.key_to_text(expected)}")
    if len(nonce) != 32:
        raise PeerAuthError("malformed challenge")
    sig = me.sign_text(crypto.PURPOSE_PEER_AUTH, nonce + theirs + me.public_key)
    code, text = await client.command(f"XUN-PEER-PROOF {sig}")
    if code == 282 and proven_ok:
        return code
    if code != 281:
        raise PeerAuthError(f"the peer did not accept our key ({code} {text}); "
                            f"does it list {me.key_text}?")
    return code


MAX_BACKOFF = 4 * 3600.0        # an agreed peer that does not answer: tried at least this often


class Feeder:
    """Pushes queued articles to one peer with MODE STREAM / CHECK / TAKETHIS."""

    def __init__(self, node: Node, peer: PeerConfig, socks_port: int | None = None,
                 retry: float = 30.0, backoff: bool = False):
        self.node, self.peer, self.socks_port, self.retry = node, peer, socks_port, retry
        self.wakeup = node.subscribe()
        # UN-RFC 0039 section 8: an agreed peer that does not answer is tried less and
        # less often, at most every few hours; configured peers every ``retry`` as before
        self.backoff, self.fails = backoff, 0

    async def run_once(self) -> int:
        """Deliver everything that is due. Returns the number the peer took."""
        store = self.node.store
        due = store.due(self.peer.name)
        if not due:
            return 0
        client = await Client.connect(self.peer.address, self.socks_port)
        try:
            if self.peer.key:
                await client.fetch_capabilities()
                await authenticate_with_key(client, self.node.key, self.peer.public_key())
                self.node.contact[self.peer.key] = time.time()       # alive (0039, 8)
            elif self.peer.password:
                await client.command(f"AUTHINFO USER {self.node_name}", (381,))
                await client.command(f"AUTHINFO PASS {self.peer.password}", (281,))
            await self._learn_carries(client)
            await client.command("MODE STREAM", (203,))
            taken = 0
            for msgid in due:
                raw = store.get(msgid)
                meta = store.get_meta(msgid)
                if (raw is None or self.node.report_hidden(msgid)      # gone, or reported (0045)
                        or (meta and not self.node.peer_carries(self.peer.name, meta[0]))):
                    store.dequeue(self.peer.name, msgid)               # not carried there (0055)
                    continue
                code, _ = await client.command(f"CHECK {msgid}")
                if code == 238:
                    client.writer.write(f"TAKETHIS {msgid}\r\n".encode() + dot_stuff(raw))
                    await client.writer.drain()
                    code, _ = await client._response()
                if code == 431:
                    store.postpone(self.peer.name, msgid, self.retry)
                else:                    # 438 not wanted, 239 taken, 439 rejected
                    store.dequeue(self.peer.name, msgid)
                    taken += code == 239
            return taken
        finally:
            await client.quit()

    async def _learn_carries(self, client: Client) -> None:
        """UN-RFC 0055 section 6: what the peer carries, from its node information, when
        it connects and at least daily. A peer that does not say is taken to carry all."""
        if not self.node.peer_info_due(self.peer.name):
            return
        if client.capability("UNSEENET-NODEINFO") is None:
            await client.fetch_capabilities()
        info: dict = {}
        if client.capability("UNSEENET-NODEINFO") is not None:
            try:
                lines = await client.multiline("LIST UNSEENET.NODEINFO", 215)
                info = json.loads(lines[0]) if lines else {}
            except (NNTPError, ValueError):
                info = {}
        self.node.peer_knows(self.peer.name, info if isinstance(info, dict) else {})

    @property
    def node_name(self) -> str:
        return self.node.config.name

    async def run_forever(self) -> None:
        while True:
            stats = self.node.stats
            ok = False
            try:
                stats.sent_to(self.peer.name, await self.run_once())
                ok = True
            except (OSError, ConnectionError, asyncio.TimeoutError) as exc:
                log.warning("peer %s unreachable: %s", self.peer.name, exc)
                stats.peer_error(self.peer.name, f"unreachable: {exc}")
            except (PeerAuthError, NNTPError) as exc:
                log.warning("peer %s: %s", self.peer.name, exc)
                stats.peer_error(self.peer.name, str(exc))
            except Exception as exc:  # noqa: BLE001
                log.exception("feed to %s failed", self.peer.name)
                stats.peer_error(self.peer.name, f"failed: {exc}")
            self.fails = 0 if ok else self.fails + 1
            wait = self.retry
            if self.backoff and self.fails:
                wait = min(self.retry * 2 ** min(self.fails, 12), MAX_BACKOFF)
            try:
                await asyncio.wait_for(self.wakeup.wait(), timeout=wait)
                self.wakeup.clear()
            except asyncio.TimeoutError:
                pass
