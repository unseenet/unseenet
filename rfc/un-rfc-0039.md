```
Unseenet Working Group                                     A. Lorensen
UN-RFC: 0039                                             December 2026
Category: Standards Track
Status: Draft
Implemented: unseenet main (unreleased); partly - sections 6-8 follow (#230)
Updates: 0005, 0016, 0055

            Unseenet: Peering Agreements Between Nodes
```

# Abstract

Two nodes peer when each pushes new articles to the other (UN-RFC 0005
section 5). Until now that took two operators who found each other,
swapped addresses and node keys by hand, edited their configuration and
restarted. This document lets two nodes that found each other in the
node announcements (UN-RFC 0055 section 5) agree to peer themselves: one
asks, the other accepts, declines or leaves it to its operator, and both
start pushing at once, both ways, without a restart. A node asks only a
node it has already pulled from well for some days, takes only a few
such peers, at most one per operator, and always keeps a source it did
not choose at random. Peers that go quiet fade out by themselves, and a
peer that sends rubbish is dropped. Peers an operator configured by hand
are never touched.

# 1. Motivation

UN-RFC 0055 section 5.5 makes a new node part of the network at once: it
pulls from a few announced nodes, they pull from it, and it sends what
its own readers post to them. Pulling needs no agreement, but it is slow
(once an hour by default) and only a node that is pulled from shares
what it holds.

Pushing is fast and steady, but needs both sides to know each other's
key, so that a node takes pushes only from its peers (UN-RFC 0016
section 6). Arranging that by hand does not grow with the network, and
the usual mistake - one side configured, the other not - leaves articles
going one way only.

What is wanted is what UN-RFC 0038 does for gateways: machines find each
other and set it up; people decide who gets in, or let their node decide
within limits.

# 2. Terms

- **Configured peer:** a peer in the operator's configuration
  (UN-RFC 0005 section 5.1, `[[peer]]`).
- **Agreed peer:** a peer this node agreed with by this document, kept in
  the node's own state, not in its configuration.
- **Candidate:** an announced node (UN-RFC 0055 section 5) this node
  pulls from and might ask.
- **Asker** and **answerer:** the node that sends `XUN-PEERING ASK`, and
  the node that answers it.

The key words "MUST", "SHOULD" and "MAY" are as in UN-RFC 0000
section 2.

# 3. Proving a Key Without Being a Peer

UN-RFC 0016 section 4 answers a valid `XUN-PEER-PROOF` from a key that
is not a configured peer with `481`. A node that supports this document
lists the capability

```
UNSEENET-PEERING
```

and answers such a proof with

```
282 key proven, not a peer
```

The connection then knows the asker's node key for the rest of the
session, but it is **not** authenticated as a peer: it is refused
`IHAVE`, `CHECK` and `TAKETHIS` as before (UN-RFC 0016 section 6). It
may use `XUN-PEERING`. A proof that fails is answered `481` as before.

Section 4 step 2 of UN-RFC 0016 still holds: the challenge (`383`) is the
same whether or not the key is a peer.

# 4. The Commands

After the key is proven (`281` or `282`), the asker sends

```
C: XUN-PEERING ASK
C: <canonical JSON body, dot-terminated>
```

with the body

| Field     | Type    | Req. | Meaning                                              |
|-----------|---------|------|------------------------------------------------------|
| `v`       | integer | yes  | `1`                                                  |
| `address` | string  | yes  | The asker's transport address (UN-RFC 0064), as announced |
| `carries` | object  | yes  | As in UN-RFC 0055 section 3.1                        |
| `note`    | string  | no   | A line for the answerer's operator, at most 200 characters |

The answerer replies with one of

```
284 accepted          (the answerer is now an agreed peer of the asker)
285 pending           (left to its operator; ask again later)
484 declined [reason] (do not ask again for 30 days)
485 not taking        (peering off, or no free place now; ask again later)
```

and `501` for a malformed body, `480` when the key was not proven.

Before it answers `284`, the answerer MUST check the asker as UN-RFC 0055
section 5.3 checks an announcement: that `address` reaches a node whose
node information names the proven key. An answerer that cannot reach it
answers `485`.

On `284` the answerer adds the asker as an agreed peer, and the asker,
on receiving it, adds the answerer. Each then pushes to the other
(UN-RFC 0005 section 5.2), authenticating with its node key, and pulls
from it (UN-RFC 0017). The groups sent are those both carry (UN-RFC 0055
section 6).

To end an agreement, either side sends, after proving its key,

```
C: XUN-PEERING DROP
S: 286 dropped
```

and both remove the other from their agreed peers. A node that cannot
reach the other side removes it anyway; the other side finds out when its
next push is refused (`480`/`481`) and removes it too.

`XUN-PEERING STATUS` answers `284`, `285`, `484` or `485` for the proven
key without changing anything, so that an asker left at `285` can learn
the operator's answer.

# 5. Who Decides

A node has a setting `peering`:

- `auto` (the default): it answers `284` itself while it has fewer
  agreed peers than `max_auto_peers` (default 4) and no agreed peer with
  the same `operator` key in its announcement (section 7); else `485`.
- `ask`: it keeps the request and answers `285`; its operator approves
  or declines it - through the node's command line, or its operator
  channel (UN-RFC 0065) where it has one. An approved request is answered
  `284` the next time the asker asks or asks for `STATUS`.
- `off`: it answers `485` to everything and asks nobody.

A key that was declined is answered `484` for 30 days without asking the
operator again. Configured peers are not affected by any of this: they
are always peers, whatever `peering` says, and win over an agreed peer
with the same key.

# 6. Whom a Node Asks

A node with `peering` `auto` or `ask` SHOULD ask, by itself, candidates
that

1. it has pulled from (UN-RFC 0055 section 5.5) with success on at least
   `peer_after_days` different days (default 3), so that a node is
   trusted for pushing only after it showed for some days that it is up,
   has the key it announced and offers articles that pass the checks -
   the pull relation is the trial;
2. announce `carries` that overlap its own beyond the infrastructure
   groups, or carry everything;
3. are not configured peers, not agreed peers, not declined in the last
   30 days, and have another `operator` key than every agreed peer.

It asks at most one candidate a day, and stops while it has
`max_auto_peers` agreed peers.

# 7. Guards Against Being Surrounded

One party with many nodes could try to become all of a new node's
sources (an eclipse). A node therefore:

- takes at most one agreed peer per `operator` key named in the
  announcements; a node that names none counts as an operator of its own;
- keeps, among the nodes it pulls from, at least one taken from the
  signed node list (UN-RFC 0010; kept by the list council from UN-RFC
  0020 on) and not chosen at random, whatever its agreed peers are;
- never drops or narrows a configured peer because of agreed peers.

The node list says which nodes its keeper vouches for, not which nodes
exist (UN-RFC 0055 section 8); it is used here only as one source the
node did not pick itself.

# 8. Peers That Go Quiet, and Peers That Misbehave

An agreed peer is **alive** when the node has had a connection with it,
either way, with the right key.

| State   | No contact for | What the node does                                   |
|---------|----------------|------------------------------------------------------|
| active  | under 1 day    | as usual                                             |
| quiet   | 1-7 days       | tries with back-off, at most every few hours; the peer does not count against `max_auto_peers` |
| asleep  | 7-30 days      | tries once a day; its operator is told once           |
| removed | 30 days, **and** the peer's announcement is stale (UN-RFC 0055 section 5.2) | removed from the agreed peers, with `XUN-PEERING DROP` if it answers |

A peer that comes back before it is removed is active again at once. A
node offline for a while for an ordinary reason, still announced, is
kept; one that is silent and no longer announced has been shut down. The
limits (`peer_quiet_days`, `peer_remove_days`) are settings, with these
defaults.

A node SHOULD count the articles an agreed peer offers that fail the
checks (signature, postage, ripening, size). When more than half of at
least 100 offers in a day fail, it drops the agreement as above and does
not ask that key again for 30 days. Configured peers are never dropped;
their operator is told instead.

# 9. Changes to Other Documents

- UN-RFC 0005 section 5.1: a node's peers are its configured peers and
  its agreed peers; agreed peers change while the node runs.
- UN-RFC 0016 section 4: `282` for a valid proof from a key that is not
  a peer, from nodes listing `UNSEENET-PEERING`.
- UN-RFC 0055 section 5.5: a node keeps at least one source from the
  signed node list (section 7), and an announced node it pulls from
  may become an agreed peer (section 6).

# 10. Rationale

**Why between the nodes, not through inboxes.** An earlier draft sent a
sealed request to the operator's inbox. Both nodes must be up to push to
each other anyway, and both already prove their node keys to each other
(UN-RFC 0016); a command on that connection needs no postage, no
operator key online and no second channel to keep in step. The operator
still decides where they want to (`ask`).

**Why the pull relation is the trial.** A node that has answered with
the right key and offered articles that pass the checks on several days
has shown what a separate "limited" stage would show. Pushing is only
added once it has.

**Why one per operator.** Operator keys are self-declared, so this does
not stop a determined party with many keys. It stops the cheap case -
many nodes under one name - and the node list source (section 7) and
random pulling (UN-RFC 0055 section 5.5) cover the rest.

# 11. Security and Privacy Considerations

- **An agreed peer gets nothing a pusher does not already get.** Nodes
  take pushes from anyone unless they require peer authentication; an
  agreed peer's articles are checked exactly as any others. What an
  agreement adds is speed and that a node that requires authentication
  takes them.
- **Asking reveals nothing new.** The asker's key and address are in its
  announcement already.
- **A node that does not want strangers** sets `peering` to `off`, or to
  `ask` and declines.
- **Flooding.** Postage and the push rate limit apply to agreed peers as
  to all peers; section 8 drops a peer that sends mostly rubbish.
- **Eclipse.** Section 7.

# Copyright Notice

Copyright (c) 2026 the persons identified as the document authors.
This document is licensed under CC BY 4.0, see `rfc/LICENSE.md`.
