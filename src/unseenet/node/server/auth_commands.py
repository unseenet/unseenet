"""Authenticating peers: AUTHINFO and node keys (XUN-PEER, UN-RFC 0016).

Part of ``Session`` (see __init__.py)."""

from __future__ import annotations

from . import *  # noqa: F403  - the module's names, as when this was one file
from .. import server as _s   # names tests patch on the module, read at call time


class AuthCommands:
    async def cmd_authinfo(self, args):
        """``AUTHINFO USER``/``PASS`` (RFC 4643): a configured peer logging in with its
        password (``281``); peers with node keys use XUN-PEER instead (UN-RFC 0016)."""
        if len(args) < 2:
            self.send("501 syntax")
        elif args[0].upper() == "USER":
            self._user = args[1]
            self.send("381 password required")
        elif args[0].upper() == "PASS" and self._user:
            for peer in self.node.config.peers:
                if (peer.name == self._user and peer.password
                        and hmac.compare_digest(peer.password.encode(), args[1].encode())):
                    self.peer = peer.name
                    self.node.stats.peer_authenticated()
                    self.send("281 authentication accepted")
                    return
            await self._auth_failed()
        else:
            self.send("482 authentication commands issued out of sequence")

    # --- peer authentication with node keys (UN-RFC 0016) ---
    async def cmd_xun_peer(self, args):
        """XUN-PEER <key>: a node claims a key; we answer with ours and a challenge."""
        if len(args) != 1:
            self.send("501 syntax: XUN-PEER <node key>")
            return
        try:
            claimed = crypto.key_from_text(args[0])
        except crypto.CryptoError:
            self.send("501 malformed key")
            return
        nonce = os.urandom(32)
        self._challenge = (claimed, nonce)
        # The same answer whether or not the key is a configured peer: no probing.
        self.send(f"383 {self.node.key.key_text} {crypto.b64(nonce)}")

    async def cmd_xun_peer_proof(self, args):
        """XUN-PEER-PROOF <signature> over nonce || our key || its key."""
        if self._challenge is None:
            self.send("482 XUN-PEER first")
            return
        claimed, nonce = self._challenge
        self._challenge = None                      # one attempt per challenge
        if len(args) != 1:
            self.send("501 syntax: XUN-PEER-PROOF <signature>")
            return
        peer = next((p for p in self.node.peers()            # configured or agreed (#230)
                     if p.key and p.public_key() == claimed), None)
        try:
            sig = crypto.sig_from_text(args[0])
        except crypto.CryptoError:
            sig = b""
        message = nonce + self.node.key.public_key + claimed
        valid = bool(sig) and crypto.verify(claimed, crypto.PURPOSE_PEER_AUTH, message, sig)
        if valid:
            self.proven_key = crypto.key_to_text(claimed)     # for XUN-PEERING (UN-RFC 0039)
        if valid and peer is None:
            self.send("282 key proven, not a peer")     # it may ask to become one (0039, 3)
            return
        if peer is not None and valid:
            self.peer = peer.name
            self.node.contact[peer.key] = time.time()   # alive, either way (UN-RFC 0039, 8)
            self.node.stats.peer_authenticated()
            self.send("281 peer authenticated")
            log.info("peer %s authenticated by key", peer.name)
            return
        await self._auth_failed()

    async def _auth_failed(self) -> None:
        self._auth_failures += 1
        await asyncio.sleep(min(self._auth_failures, 5))     # slow down guessing
        self.send("481 authentication failed")
        if self._auth_failures >= 3:
            await self.writer.drain()
            raise ConnectionError("too many failed authentications")

    # --- peering agreements (UN-RFC 0039, draft; #230) ---
    async def cmd_xun_peering(self, args):
        """XUN-PEERING ASK|DROP|STATUS, after the key is proven (281 or 282)."""
        from ..peering_requests import MAX_BODY, answer, status
        from .. import agreed
        what = args[0].upper() if args else ""
        key = getattr(self, "proven_key", None)
        if what == "ASK":
            try:
                raw = await read_block(self.reader, MAX_BODY + 1024)
            except ValueError:
                self.send("501 request too large")
                return
            if key is None:
                self.send("480 prove your node key first (XUN-PEER)")
                return
            code, text = await answer(self.node, key, raw)
            self.send(f"{code} {text}")
        elif what in ("DROP", "STATUS"):
            if key is None:
                self.send("480 prove your node key first (XUN-PEER)")
                return
            if what == "STATUS":
                code, text = status(self.node, key)
                self.send(f"{code} {text}")
                return
            if getattr(self.node, "data_dir", None) is not None and agreed.remove(self.node.data_dir, key):
                log.info("peering with %s ended by the other side", key)
            self.send("286 dropped")
        else:
            self.send("501 syntax: XUN-PEERING ASK|DROP|STATUS")
