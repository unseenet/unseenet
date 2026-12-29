"""Update an Unseenet stick in place, keeping data/ (issue #68).

    python -m unseenet.update [--media PATH] [--channel stable|dev] [--zip FILE]
                              [--check] [--yes] [--no-tor]

The stick is one FAT partition of ordinary files (unseenet-bootable's tools/image). An update
replaces the system files with those of a newer release's update zip,
``unseenet-<version>-x86_64-update.zip``, and never touches ``data/``.

Where from: the newest signed checksums are looked for on GitHub *and* in the
project channel ``unseenet.releases``, and the zip is taken from GitHub or any
mirror that has that version - web entrances can be mirrors, found in the signed
list of entrances and reached over Tor (#264). Only files that match the signed
checksums are used, so where they came from does not matter.

Trust: a release's ``SHA256SUMS.txt`` is signed (``SHA256SUMS.txt.sig``) and the
zip must match its checksum. The *stable* channel accepts only the project key,
used by the maintainer from the owner vault (tools/project/sign_release.py);
*dev* also accepts the release key that CI signs development builds with. Both
public keys are pinned below. See docs/bootable.md, "Updating".

How files are replaced: one at a time, each written next to the old one and
renamed over it, so a file is never half-written. The stick usually has too
little free room for a second copy of the system, so there is no previous
version to go back to yet (issue #68, steps 3 and 4). ``ldlinux.sys`` is never
touched, and the syslinux ``.c32`` files only when the syslinux version is the
same as the one on the stick (they must match ``ldlinux.sys``).

Two products (#264): the terminal client (``unseenet-<version>-<kind>.zip``) and the
graphical client (``unseenet-gui-<version>-<kind>.zip``, built in unseenet-portable and
signed in the same ``SHA256SUMS.txt``). Both can be in one folder and share ``data/``;
each keeps its own version and file list (``UNSEENET-VERSION``/``UNSEENET-FILES``,
``UNSEENET-GUI-VERSION``/``UNSEENET-GUI-FILES``), is updated on its own
(``--product terminal|gui``; a folder with only the graphical client is ``gui``), and
never removes a file the other one lists.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import http.client
import json
import os
import random
import re
import shutil
import socket
import ssl
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable
from urllib.parse import urlsplit

from . import __version__
from .core import crypto
from .known_nodes import ENTRANCES_GROUP, PROJECT_KEY, RELEASES_GROUP

PURPOSE_RELEASE = crypto.PURPOSE_RELEASE
# CI signs development builds with a release key (GitHub secret UNSEENET_RELEASE_KEY):
# unseenet's own, and the one the build repositories share (#549, #550), made with
# tools/project/new_release_key.py. Both are trusted while unseenet still builds.
DEV_RELEASE_KEY = "ed25519:clbv6765nyz74fxm5qb4ktmdtuyotgxe3h3yozjlgneh7jserf2a"
BUILD_REPOS_RELEASE_KEY = "ed25519:hmkki7rxa52zur5syjlrc4hqz6h63fyi7ac6hbxegrbpotxgbvla"   # portable, bootable
DEV_RELEASE_KEYS: tuple[str, ...] = (DEV_RELEASE_KEY, BUILD_REPOS_RELEASE_KEY)
TRUSTED = {"stable": (PROJECT_KEY,), "dev": (PROJECT_KEY, *DEV_RELEASE_KEYS)}

REPO = "https://github.com/unseenet/unseenet"
# Where releases are looked for, in order (#546): the build repos the portable zips
# and the bootable images come from, then this repo, where they were until 0.6.
# Where a file comes from does not matter for trust: it must match the signed sums.
RELEASE_REPOS = ("https://github.com/unseenet/unseenet-portable",
                 "https://github.com/unseenet/unseenet-bootable",
                 REPO)
SUMS = "SHA256SUMS.txt"
SIG = SUMS + ".sig"
# What a release offers: one zip per kind of installation (see stick_kind)
ASSET = re.compile(r"^(?P<product>unseenet(?:-gui)?)-(?P<version>[0-9][0-9A-Za-z.+]*?)-"
                   r"(?P<what>x86_64-update|usb|linux-x86_64|windows-x86_64|macos-aarch64|"
                   r"macos-x86_64)\.zip$")
PLATFORMS = ("linux-x86_64", "windows-x86_64", "macos-aarch64", "macos-x86_64")
TOP = "Unseenet"                     # the portable zips' top folder
OLD_SUFFIX = ".unseenet-old"         # Windows: a program in use, moved aside
VERSION_FILE = "UNSEENET-VERSION"
FILES_LIST = "UNSEENET-FILES"        # what this version put on the stick (removed by the next)
MARKER = "UPDATING"                  # on the stick while files are being replaced
SYSLINUX = "boot/syslinux"
SYSLINUX_VERSION = SYSLINUX + "/SYSLINUX-VERSION"
GUI_MARKER = "UPDATING-GUI"
NEVER = {"data", "ldlinux.sys", MARKER, GUI_MARKER}   # never in an update, never removed
KERNEL = ("boot/vmlinuz-lts", "boot/initramfs-lts", "boot/modloop-lts")   # replaced last


class UpdateError(Exception):
    pass


@dataclass(frozen=True)
class Product:
    """What is updated (#264): its zips' name, and its own version, file list and marker
    in the folder, so the terminal and the graphical client can share one folder."""
    name: str                # the zips: <name>-<version>-<kind>.zip
    label: str
    version_file: str
    files_list: str
    marker: str
    prefix: str = ""         # its program folders: <prefix><platform>/


TERMINAL = Product("unseenet", "Unseenet", VERSION_FILE, FILES_LIST, MARKER)
GRAPHICAL_CLIENT = Product("unseenet-gui", "Unseenet graphical", "UNSEENET-GUI-VERSION",
                           "UNSEENET-GUI-FILES", GUI_MARKER, "gui-")
PRODUCTS = {"terminal": TERMINAL, "gui": GRAPHICAL_CLIENT}


# ----------------------------------------------------------------------
# Versions
# ----------------------------------------------------------------------
def version_key(v: str) -> tuple:
    """Order versions as PEP 440 does, for the parts Unseenet uses:
    0.3.0.dev1 < 0.3.0a1.dev2 < 0.3.0a1 < 0.3.0b1 < 0.3.0rc1 < 0.3.0
    < 0.3.0.post1.dev1 < 0.3.0.post1 < 0.3.1.dev1. A post-release (``.postN``) is a
    rebuild of a bundle with the same core and newer clients (#546).
    """
    m = re.match(r"^v?(\d+(?:\.\d+)*)(?:(a|b|rc)(\d+))?(?:\.post(\d+))?(?:\.dev(\d+))?",
                 v.strip())
    if not m:
        return ((-1,), (-2, 0), -1, (0, 0))
    release = tuple(int(x) for x in m.group(1).split("."))
    release += (0,) * (4 - len(release))
    phase, num, post, dev = m.group(2), m.group(3), m.group(4), m.group(5)
    if phase:
        pre = ({"a": 0, "b": 1, "rc": 2}[phase], int(num))
    elif dev and not post:
        pre = (-1, 0)              # X.devN comes before every pre-release of X
    else:
        pre = (3, 0)               # the release itself comes after all of them
    postkey = int(post) if post else 0
    devkey = (0, int(dev)) if dev else (1, 0)   # a dev build comes before what it builds up to
    return (release, pre, postkey, devkey)


def stick_version(media: Path, product: Product = TERMINAL) -> str:
    """The version of ``product`` in the folder. The terminal client without its file
    is this program's; the graphical client without its file is older than any (its
    first builds had none)."""
    unknown = __version__ if product is TERMINAL else "0"
    try:
        return (media / product.version_file).read_text().strip() or unknown
    except OSError:
        return unknown


# ----------------------------------------------------------------------
# Signed checksums
# ----------------------------------------------------------------------
def signature_text(sums: bytes, identity: crypto.Identity) -> str:
    """The contents of SHA256SUMS.txt.sig: which key, and its signature over the sums."""
    return (f"Unseenet release signature\nkey: {identity.key_text}\n"
            f"signature: {identity.sign_text(PURPOSE_RELEASE, sums)}\n")


def signature_blocks(sig: str) -> list[tuple[str, str]]:
    """(key, signature) of each block of a SHA256SUMS.txt.sig (UN-RFC 0062 section 4:
    one or more, separated by an empty line)."""
    out = []
    for block in re.split(r"\n\s*\n", sig.replace("\r\n", "\n")):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        key, signature = fields.get("key", "").strip(), fields.get("signature", "").strip()
        if key or signature:
            out.append((key, signature))
    return out


def add_signature(sig: str | None, sums: bytes, identity: crypto.Identity) -> str:
    """``sig`` with this key's block added (once): signers sign one after another, in any
    order. The project key's block is kept last: 0.7 and older read only the last block
    and know only that key, so with a reserve key's last they would refuse the release."""
    blocks = [b for b in re.split(r"\n\s*\n", (sig or "").strip()) if b.strip()]
    if any(k == identity.key_text for k, _ in signature_blocks(sig or "")):
        return "\n\n".join(blocks) + "\n"
    blocks.append(signature_text(sums, identity))
    blocks.sort(key=lambda b: any(k == PROJECT_KEY for k, _ in signature_blocks(b)))
    return "\n".join(b.rstrip("\n") + "\n" for b in blocks)


def check_signature(sums: bytes, sig: str, channel: str, keys=None) -> str:
    """The first key that signed ``sums`` if, with the others, enough keys trusted for
    ``channel`` signed it (``keys``: the publisher's key list, UN-RFC 0062 section 3 -
    by default the pinned one, which before key lists is the project key alone); else
    UpdateError. Development builds may also be signed by the CI keys."""
    from . import release_keys as rk
    kl = keys or rk.first()
    if kl.seq == 0:                                # no key list yet: as before
        trusted, need, ci = set(TRUSTED.get(channel, ())), 1, set()
    else:
        ci = (set(TRUSTED.get("dev", ())) - set(TRUSTED.get("stable", ()))
              if channel == "dev" else set())
        trusted, need = set(kl.keys) | ci, kl.threshold_for(channel)
    good: list[str] = []
    blocks = signature_blocks(sig)
    for key, signature in blocks:
        if key not in trusted or key in good:
            continue
        try:
            ok = crypto.verify(crypto.key_from_text(key), PURPOSE_RELEASE, sums,
                               crypto.sig_from_text(signature))
        except crypto.CryptoError as exc:
            raise UpdateError(f"{SIG}: {exc}") from exc
        if not ok:
            raise UpdateError(f"the signature on {SUMS} is wrong: it was changed after signing")
        good.append(key)
    if not good:
        key = blocks[0][0] if blocks else ""
        raise UpdateError(f"{SIG} is signed by a key not trusted for {channel}: {key or '-'}")
    if set(good) & ci:
        need = 1                                   # a CI build: its own key is enough
    if len(good) < need:
        raise UpdateError(f"{SIG} has {len(good)} of the {need} signatures {channel} "
                          f"releases need")
    return good[0]


def parse_sums(sums: bytes) -> dict[str, str]:
    """``sha256sum`` output: file name -> hex digest."""
    out = {}
    for line in sums.decode("utf-8", "replace").splitlines():
        parts = line.split()
        if len(parts) == 2 and re.fullmatch(r"[0-9a-f]{64}", parts[0]):
            out[parts[1].lstrip("*").removeprefix("./")] = parts[0]
    return out


def asset_in(sums: dict[str, str], what: str, product: Product = TERMINAL) -> tuple[str, str]:
    """(file name, version) of ``product``'s zip for ``what`` that a release's checksums list."""
    for name in sums:
        m = ASSET.match(name)
        if m and m.group("what") == what and m.group("product") == product.name:
            return name, m.group("version")
    raise UpdateError(f"this release has no {product.name} {what} zip (it is older than updating)")


def versions_in(sums: dict[str, str]) -> dict[str, str]:
    """The version of each product a release's checksums list: {"unseenet": "0.8.0",
    "unseenet-gui": "0.7.0"}."""
    out: dict[str, str] = {}
    for name in sums:
        m = ASSET.match(name)
        if m:
            out.setdefault(m.group("product"), m.group("version"))
    return out


def update_zip_in(sums: dict[str, str]) -> tuple[str, str]:
    """The bootable image's update zip (every release that can be updated to has one)."""
    return asset_in(sums, "x86_64-update")


def stick_kind(root: Path, product: Product = TERMINAL) -> str:
    """Which of a release's zips updates ``root``: a bootable stick takes the update
    zip (it has the portable builds too), a USB folder with every platform the usb
    zip, and a folder with one platform that platform's zip."""
    if product is TERMINAL and (root / "unseenet.apkovl.tar.gz").exists():
        return "x86_64-update"
    present = [p for p in PLATFORMS if (root / (product.prefix + p)).is_dir()]
    return present[0] if len(present) == 1 else "usb"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ----------------------------------------------------------------------
# Downloading (over Tor when a SOCKS port is given)
# ----------------------------------------------------------------------
def _tls() -> ssl.SSLContext:
    """The system's certificates, or certifi's where it has none (a frozen build of
    Python often looks in the build machine's folders)."""
    ctx = ssl.create_default_context()
    if ctx.cert_store_stats().get("x509_ca", 0) == 0:
        try:
            import certifi
            ctx = ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            pass
    return ctx


class _Conn(http.client.HTTPSConnection):
    def __init__(self, host: str, socks_port: int | None):
        super().__init__(host, timeout=90, context=_tls())
        self.socks_port = socks_port

    def connect(self) -> None:
        if self.socks_port:
            from python_socks.sync import Proxy
            proxy = Proxy.from_url(f"socks5://127.0.0.1:{self.socks_port}", rdns=True)
            raw = proxy.connect(self.host, self.port or 443, timeout=90)
            raw.settimeout(90)
        else:
            raw = socket.create_connection((self.host, self.port or 443), 90)
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


class _OnionConn(http.client.HTTPConnection):
    """Plain HTTP to an onion address: Tor already encrypts and authenticates it."""
    def __init__(self, host: str, socks_port: int):
        super().__init__(host, timeout=120)
        self.socks_port = socks_port

    def connect(self) -> None:
        from python_socks.sync import Proxy
        proxy = Proxy.from_url(f"socks5://127.0.0.1:{self.socks_port}", rdns=True)
        self.sock = proxy.connect(self.host, self.port or 80, timeout=120)
        self.sock.settimeout(120)


def release_url(channel: str, name: str, version: str | None = None, repo: str = REPO) -> str:
    if channel == "dev":
        return f"{repo}/releases/download/dev/{name}"
    if version:
        return f"{repo}/releases/download/v{version}/{name}"
    return f"{repo}/releases/latest/download/{name}"


def release_urls(channel: str, name: str, version: str | None = None,
                 sources=None, project: bool = True) -> list[str]:
    """Where ``name`` is, in the order tried: the release sources the network gave (#902),
    in each of RELEASE_REPOS, then GitHub's addresses for each."""
    out = []
    if sources is not None and (version or channel == "dev"):
        tag = "dev" if channel == "dev" else f"v{version}"
        for repo in RELEASE_REPOS:
            out += sources.file_urls(urlsplit(repo).path.rsplit("/", 1)[1], tag, name)
    if project and (sources is None or not sources.updated):   # built in: until a list is known
        out += [release_url(channel, name, version, repo) for repo in RELEASE_REPOS]
    return list(dict.fromkeys(out))


SOURCES_FILE = "data/release-sources.json"      # the newest list seen, on the stick (#902)
KEYS_FILE = "data/release-keys.json"            # the newest key list counted (UN-RFC 0062, #822)


def _kept(media: Path, name: str, group: str) -> dict:
    """What a file under data/ keeps for the publisher ``group`` (files from before
    publishers were chosen are the project's)."""
    try:
        d = json.loads((media / name).read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict) or d.get("group", RELEASES_GROUP) != group:
        return {}
    return d


def _keep(media: Path, name: str, data: dict, group: str) -> None:
    try:
        (media / name).parent.mkdir(parents=True, exist_ok=True)
        (media / name).write_text(json.dumps({**data, "group": group}, indent=1))
    except OSError:
        pass


def kept_sources(media: Path, group: str = RELEASES_GROUP):
    """The newest list of release sources kept for the publisher, or its built-in one:
    the project's GitHub and PyPI, and for any other publisher none - it says itself
    where its files are (UN-RFC 0062 section 6.3)."""
    from . import release_sources as rs
    d = _kept(media, SOURCES_FILE, group)
    base = rs.BUILT_IN if group == RELEASES_GROUP else rs.Sources((), (rs.PYPI,), "")
    if not d:
        return base
    got = rs.newest([], {k: v for k, v in d.items() if k not in ("council", "group")})
    return got if got.updated else base


def kept_council(media: Path, group: str = RELEASES_GROUP) -> str | None:
    """The council's sources list kept on the stick (UN-RFC 0020 section 6.8), if any."""
    got = _kept(media, SOURCES_FILE, group).get("council")
    return got if isinstance(got, str) else None


def keep_sources(media: Path, sources, council: str | None = None,
                 group: str = RELEASES_GROUP) -> None:
    if not sources.updated:
        return
    data = sources.to_dict()
    if council:
        data["council"] = council
    _keep(media, SOURCES_FILE, data, group)


def kept_keys(media: Path, group: str = RELEASES_GROUP) -> str | None:
    """The newest key list counted on this stick before, for the publisher (its body)."""
    got = _kept(media, KEYS_FILE, group).get("body")
    return got if isinstance(got, str) else None


def keep_keys(media: Path, kl, group: str = RELEASES_GROUP) -> None:
    if not kl.seq or kl.body == kept_keys(media, group):
        return
    _keep(media, KEYS_FILE, {"body": kl.body}, group)


def from_github(channel: str, what: str, socks_port: int | None,
                product: Product = TERMINAL, keys=None) -> tuple[list[Release], list[str]]:
    """The signed releases for ``what`` in every release repo, and what went wrong where.

    Each build repo signs the sums of its own files, so a repo without ``what`` is no
    error as long as another one has it."""
    found: list[Release] = []
    problems: list[str] = []
    for repo in RELEASE_REPOS:
        try:
            sums = fetch(release_url(channel, SUMS, repo=repo), socks_port)
            sig = fetch(release_url(channel, SIG, repo=repo), socks_port).decode("utf-8", "replace")
            found.append(check_release(sums, sig, channel, what, product, keys))
        except UpdateError as exc:
            problems.append(f"{urlsplit(repo).path.strip('/')}: {exc}")
    return found, ([] if found else problems)


def fetch(url: str, socks_port: int | None, dest: Path | None = None,
          progress: Callable[[int, int], None] | None = None) -> bytes:
    """GET ``url`` over HTTPS, following GitHub's redirects; into ``dest`` if given."""
    for _ in range(6):
        u = urlsplit(url)
        onion = u.scheme == "http" and (u.hostname or "").endswith(".onion") and socks_port
        if not onion and (u.scheme != "https" or not u.hostname):
            raise UpdateError(f"refusing a non-HTTPS address: {url}")
        conn = _OnionConn(u.hostname, socks_port) if onion else _Conn(u.hostname, socks_port)
        try:
            conn.request("GET", (u.path or "/") + (f"?{u.query}" if u.query else ""),
                         headers={"User-Agent": f"unseenet-update/{__version__}"})
            r = conn.getresponse()
            if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                url = r.getheader("Location") or ""
                continue
            if r.status == 404:
                raise UpdateError(f"not found: {url} (the release may be older than updating, "
                                  "or not signed yet)")
            if r.status != 200:
                raise UpdateError(f"{url}: HTTP {r.status} {r.reason}")
            if dest is None:
                return r.read()
            total, done = int(r.getheader("Content-Length") or 0), 0
            with open(dest, "wb") as f:
                while chunk := r.read(1 << 18):
                    f.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
            return b""
        except (OSError, http.client.HTTPException) as exc:
            raise UpdateError(f"cannot download {url}: {exc}") from exc
        finally:
            conn.close()
    raise UpdateError(f"too many redirects: {url}")


# ----------------------------------------------------------------------
# Replacing the files on the stick
# ----------------------------------------------------------------------
def _member(name: str) -> str:
    """A zip member as a safe relative path; UpdateError for anything else."""
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or "\\" in name or not p.parts or ":" in p.parts[0]:
        raise UpdateError(f"unsafe file name in the update zip: {name!r}")
    if p.parts[0].lower() in NEVER or p.name.lower() in NEVER:
        raise UpdateError(f"the update zip may not contain {name!r}")
    return p.as_posix()


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def _is_link(info: zipfile.ZipInfo) -> bool:
    return info.create_system == 3 and (info.external_attr >> 16) & 0o170000 == 0o120000


def product_of(media: Path, asked: str | None = None) -> Product:
    """``--product``, else the graphical client in a folder that has only it."""
    if asked:
        return PRODUCTS[asked]
    if (media / GRAPHICAL).exists() and not (media / VERSION_FILE).exists():
        return GRAPHICAL_CLIENT
    return TERMINAL


@dataclass
class Plan:
    version: str
    replace: list[str]          # paths on the stick, in the order they are written (kernel last)
    remove: list[str]           # what the old version put there and the new one does not
    keep_syslinux: bool         # the stick's .c32 files stay (they match its ldlinux.sys)
    room: int                   # free bytes needed on the stick
    prefix: str = ""            # the zip's top folder ("Unseenet/" in the portable zips)


def make_plan(media: Path, zf: zipfile.ZipFile, product: Product = TERMINAL) -> Plan:
    raw = [n for n in zf.namelist() if not n.endswith("/")]
    prefix = TOP + "/" if raw and all(n.startswith(TOP + "/") for n in raw) else ""
    names = [_member(n[len(prefix):]) for n in raw]
    if product.version_file not in names:
        raise UpdateError(f"not an update zip of {product.label}: it has no {product.version_file}")
    version = zf.read(prefix + product.version_file).decode("utf-8", "replace").strip()
    new_sl = zf.read(prefix + SYSLINUX_VERSION).decode().strip() \
        if SYSLINUX_VERSION in names else ""
    old_sl = _read(media / SYSLINUX_VERSION)
    keep = not (old_sl and new_sl and old_sl == new_sl)
    if keep:     # unknown or different: the .c32 files must stay those ldlinux.sys knows
        names = [n for n in names if not (n.startswith(SYSLINUX + "/")
                                          and (n.endswith(".c32") or n == SYSLINUX_VERSION))]
    # the version file last but the kernel: a stick that says "new" has all of it
    order = (product.version_file, product.files_list, *KERNEL)
    names.sort(key=lambda n: (order.index(n) + 1 if n in order else 0, n))
    lower = {n.lower() for n in names}
    # what the other product in the folder put there stays (they share LICENSES/ etc.)
    others = {line.strip().lower() for p in PRODUCTS.values() if p is not product
              for line in _read(media / p.files_list).splitlines()}
    lower |= others
    remove = []
    for line in _read(media / product.files_list).splitlines():
        try:
            old = _member(line.strip())
        except UpdateError:
            continue
        if old.lower() not in lower and (media / old).is_file() \
                and not (keep and old.startswith(SYSLINUX + "/")):
            remove.append(old)
    # One file at a time: each old file is freed when the new one replaces it,
    # except the modloop (mounted until the reboot) and, on Windows, programs
    # that are running - but those are few, so the largest file plus some room.
    largest = max((zf.getinfo(prefix + n).file_size for n in names), default=0)
    return Plan(version, names, remove, keep, largest + (64 << 20), prefix)


def _sync() -> None:
    if hasattr(os, "sync"):
        os.sync()


def _replace(tmp: Path, dest: Path) -> None:
    """Rename ``tmp`` over ``dest``; on Windows a running program is moved aside first."""
    try:
        os.replace(tmp, dest)
    except PermissionError:
        aside = dest.with_name(dest.name + OLD_SUFFIX)
        n = 0
        while aside.exists():
            try:
                aside.unlink()
            except OSError:
                n += 1
                aside = dest.with_name(f"{dest.name}.{n}{OLD_SUFFIX}")
        os.replace(dest, aside)          # Windows lets a file in use be renamed
        os.replace(tmp, dest)


def clean_old(root: Path) -> None:
    """Delete files an earlier update moved aside because they were in use."""
    for top in root.iterdir() if root.is_dir() else ():
        if top.name.lower() == "data":
            continue
        for p in ([top] if top.is_file() else top.rglob("*" + OLD_SUFFIX)):
            if p.name.endswith(OLD_SUFFIX):
                try:
                    p.unlink()
                except OSError:
                    pass


def _write_file(zf: zipfile.ZipFile, info: zipfile.ZipInfo, dest: Path) -> None:
    """Write one file next to ``dest`` and rename it over it."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".new")
    with zf.open(info) as src, open(tmp, "wb") as out:
        shutil.copyfileobj(src, out, 1 << 20)
        out.flush()
        os.fsync(out.fileno())
    mode = (info.external_attr >> 16) & 0o777
    if mode and os.name != "nt":
        try:
            os.chmod(tmp, mode)
        except OSError:                  # FAT: no modes to keep
            pass
    _replace(tmp, dest)


def _resolve(member: str, target: str) -> str:
    parts: list[str] = []
    for part in (PurePosixPath(member).parent / target).as_posix().split("/"):
        if part == "..":
            parts = parts[:-1]
        elif part not in ("", "."):
            parts.append(part)
    return "/".join(parts)


def _write_link(zf: zipfile.ZipFile, info: zipfile.ZipInfo, dest: Path) -> None:
    """A symbolic link (the macOS builds have some): made as a link where the file
    system has them, else (FAT) a copy of what it points to, as the image does."""
    target = zf.read(info).decode()
    # Windows: links need privileges and a POSIX-style relative target makes a link
    # Windows cannot open, so there the copy is used, as on FAT
    if os.name != "nt" and not (dest.is_dir() and not dest.is_symlink()):
        tmp = dest.with_name(dest.name + ".new")
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if tmp.is_symlink() or tmp.exists():
                tmp.unlink()
            os.symlink(target, tmp)
            _replace(tmp, dest)
            return
        except (OSError, NotImplementedError):
            pass
    resolved = _resolve(info.filename, target)
    members = {i.filename: i for i in zf.infolist() if not i.filename.endswith("/")}
    if resolved in members:
        src = members[resolved]
        (_write_link if _is_link(src) else _write_file)(zf, src, dest)
        return
    for name, sub in members.items():    # a link to a folder: copy the folder
        if name.startswith(resolved + "/"):
            out = dest / name[len(resolved) + 1:]
            (_write_link if _is_link(sub) else _write_file)(zf, sub, out)


def apply(media: Path, zip_path: Path, say: Callable[[str], None] = print,
          product: Product = TERMINAL) -> Plan:
    """Replace the stick's system files with those in ``zip_path``. data/ is not touched."""
    clean_old(media)
    with zipfile.ZipFile(zip_path) as zf:
        plan = make_plan(media, zf, product)
        free = shutil.disk_usage(media).free
        if free < plan.room:
            raise UpdateError(f"the stick needs {plan.room >> 20} MB free for the update and "
                              f"has {free >> 20} MB; delete something outside data/, or "
                              "start again with a fresh copy (keep a copy of data/ first)")
        (media / product.marker).write_text(plan.version + "\n")
        _sync()
        for i, name in enumerate(plan.replace, 1):
            info = zf.getinfo(plan.prefix + name)
            (_write_link if _is_link(info) else _write_file)(zf, info, media / name)
            if i % 100 == 0 or name in KERNEL:
                say(f"  {i}/{len(plan.replace)} files")
        for name in plan.remove:
            try:
                (media / name).unlink(missing_ok=True)
            except OSError:              # in use (Windows): gone at the next update
                pass
    _sync()
    (media / product.marker).unlink(missing_ok=True)
    _sync()
    return plan


def unfinished(media: Path, product: Product = TERMINAL) -> str | None:
    """The version an interrupted update was writing, if any."""
    return _read(media / product.marker) or None


# ----------------------------------------------------------------------
# Finding a release, and the command line
# ----------------------------------------------------------------------
@dataclass
class Release:
    channel: str
    version: str
    zip_name: str
    sha256: str
    signed_by: str
    release: str = ""        # the terminal client's version in the same sums (mirrors keep by it)


def check_release(sums: bytes, sig: str, channel: str, what: str = "x86_64-update",
                  product: Product = TERMINAL, keys=None) -> Release:
    """What a release's signed checksums offer; UpdateError unless enough of the
    publisher's keys (``keys``, UN-RFC 0062) signed them."""
    signer = check_signature(sums, sig, channel, keys)
    table = parse_sums(sums)
    name, version = asset_in(table, what, product)
    return Release(channel, version, name, table[name], signer,
                   versions_in(table).get(TERMINAL.name, version))


# ----------------------------------------------------------------------
# Through the network (#264): the checksums in unseenet.releases, and mirrors
# ----------------------------------------------------------------------
_POST_HEAD = re.compile(r"^Unseenet (?P<version>[0-9][0-9A-Za-z.+]*), (?P<channel>stable|dev)$")
MIRROR_PATH = "mirror/{channel}/{name}"         # on an entrance that mirrors releases


def release_post(sums: bytes, sig: str, channel: str, keys=None) -> tuple[str, str]:
    """(subject, body) of the post in unseenet.releases that carries a release's
    checksums and their signature, unchanged. Only one that checks out is made.

    The sums are a portable build's (unseenet-portable) or a bootable image's
    (unseenet-bootable, with the update zip): either names the version (#550)."""
    for what in ("linux-x86_64", "x86_64-update"):
        try:
            rel = check_release(sums, sig, channel, what, keys=keys)
            break
        except UpdateError as exc:
            problem = exc
    else:
        raise problem
    return (f"Unseenet {rel.version}",
            f"Unseenet {rel.version}, {channel}\n\n{SUMS}:\n{sums.decode()}\n{SIG}:\n{sig}")


def parse_release_post(body: str) -> tuple[str, bytes, str] | None:
    """(channel, sums, sig) from such a post; None for anything else. Nothing in it is
    trusted until check_release() has checked the signature."""
    lines = body.replace("\r\n", "\n").split("\n")
    m = _POST_HEAD.match(lines[0]) if lines else None
    if not m or f"{SUMS}:" not in lines or f"{SIG}:" not in lines:
        return None
    i, j = lines.index(f"{SUMS}:"), lines.index(f"{SIG}:")
    if j < i:
        return None
    sums = "\n".join(lines[i + 1:j]).strip("\n") + "\n"
    sig = "\n".join(lines[j + 1:]).strip("\n") + "\n"
    return m.group("channel"), sums.encode(), sig


async def _newest_bodies(c, group: str, n: int) -> list[str]:
    from .core.article import Article
    try:
        _, low, high = await c.group(group)
    except Exception:                     # noqa: BLE001  the node does not carry it
        return []
    out = []
    for num in range(high, max(low, high - n + 1) - 1, -1):
        raw = await c.article(str(num))
        if raw:
            try:
                out.append(Article.from_bytes(raw).body)
            except ValueError:
                pass
    return out


async def from_network(socks_port: int, group: str = RELEASES_GROUP) -> tuple[list[str], list[str]]:
    """The newest posts in a publisher's releases channel (the project's by default), and
    the onion addresses in the newest lists of entrances, from the first known node
    that answers."""
    from .known_nodes import builtin_list, parse_entrance_list
    from .nntp import Client
    nodes = [n.address for n in builtin_list()[1]]
    for address in random.sample(nodes, len(nodes)):
        try:
            c = await asyncio.wait_for(Client.connect(address, socks_port), 120)
        except Exception:                 # noqa: BLE001  the next node
            continue
        try:
            releases = await _newest_bodies(c, group, 30)
            from . import release_keys as rk     # the key list's chain (UN-RFC 0062 3)
            releases += await rk.read_votes(c, group)
            from . import release_sources as rs  # a council keeps the sources (UN-RFC 0020 6.8)
            for council in sorted(rs.moved_to_in(releases))[:3]:
                got = await rs.read_council(c, council, group)
                if got is not None:
                    releases.append(got)
            try:                         # and the newest lists of release sources (#902)
                from . import release_sources as rs
                releases += (await rs.read_group(c, group, (rs.HEAD,), limit=3))[rs.HEAD]
            except Exception:  # noqa: BLE001 - an older node without HDR: the posts above
                pass
            onions = []
            for body in await _newest_bodies(c, ENTRANCES_GROUP, 3):
                try:
                    onions += [e["onion"] for e in parse_entrance_list(body)[1] if e["onion"]]
                except ValueError:
                    continue
            return releases, list(dict.fromkeys(onions))
        except Exception:                 # noqa: BLE001  the next node
            continue
        finally:
            try:
                await c.quit()
            except Exception:             # noqa: BLE001
                pass
    return [], []


def mirrors_with(onions: list[str], channel: str, version: str, socks_port: int) -> list[str]:
    """Base addresses of the entrances that mirror this version (they say so in
    /.well-known/unseenet-entrance), in random order."""
    out = []
    for onion in random.sample(onions, len(onions)):
        try:
            info = json.loads(fetch(f"http://{onion}/.well-known/unseenet-entrance", socks_port))
            # every version it has ("mirror_all": a bootable image can be at another version
            # than the portable builds, unseenet-entrance#44), else the one "mirror" names
            every = (info.get("mirror_all") or {}).get(channel)
            if version in (every if isinstance(every, list) else [(info.get("mirror") or {}).get(channel)]):
                out.append(f"http://{onion}/")
        except (UpdateError, ValueError, AttributeError):
            continue
    return out


def find_stick() -> Path | None:
    """The stick this runs from, or None - also when looking is not allowed here (a
    computer's own /boot/efi, say): then there is no stick to update."""
    from .portable import portable_root
    try:
        root = portable_root()
        if root is not None:
            return root
        from .boot import find_media
        return find_media()
    except (ImportError, OSError):
        return None


def _remount_rw(media: Path) -> None:
    if not os.access(media, os.W_OK) and sys.platform.startswith("linux"):
        import subprocess
        subprocess.run(["mount", "-o", "remount,rw", str(media)], capture_output=True)


def _progress(done: int, total: int) -> None:
    if total:
        print(f"\r  {done >> 20} of {total >> 20} MB ({done * 100 // total}%)", end="", flush=True)


def _ask(question: str, yes: bool) -> bool:
    if yes:
        return True
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes", "j", "ja")
    except EOFError:
        return False


GRAPHICAL = "README-graphical.txt"      # a folder or stick of unseenet-gui's builds


def run(args: argparse.Namespace, socks_port: int | None) -> int:
    media: Path = args.media
    product = product_of(media, getattr(args, "product", None))
    current = stick_version(media, product)
    what = stick_kind(media, product)
    if product is GRAPHICAL_CLIENT and what == "x86_64-update":
        raise UpdateError("the bootable image has no graphical client to update")
    print(f"This stick: {product.label} {current}  ({media})")
    from . import publishers as pb
    from . import release_keys as rk
    pub = pb.followed(media)
    if pub is None:
        raise UpdateError("this stick follows no publisher: add one first "
                          "(unseenet publishers add <its releases channel>)")
    group, start = pub.group, pub.first_list()
    if not pub.is_project:
        print(f"Publisher: {pub.name or pub.group} ({pub.fingerprint})")
    if (left := unfinished(media, product)):
        print(f"An update to {left} did not finish; it is done again now.")
    if args.zip:                       # offline: the zip, with the release's sums and signature
        m = ASSET.match(args.zip.name)
        if not m or m.group("what") != what or m.group("product") != product.name:
            raise UpdateError(f"{args.zip.name} is not the zip for this stick: it needs "
                              f"{product.name}-<version>-{what}.zip")
        folder = args.zip.parent
        try:
            sums, sig = (folder / SUMS).read_bytes(), (folder / SIG).read_text()
        except OSError:
            raise UpdateError(f"put {SUMS} and {SIG} from the same release next to the zip")
        keys, _ = rk.newest([], kept_keys(media, group), start)
        try:
            rel = check_release(sums, sig, "stable", what, product, keys)
        except UpdateError:              # a file you chose: a development build will do too
            rel = check_release(sums, sig, "dev", what, product, keys)
        if rel.zip_name != args.zip.name:
            raise UpdateError(f"{SUMS} is for {rel.zip_name}, not {args.zip.name}")
    else:
        print(f"Looking for the newest {args.channel} release (GitHub and the network) ...")
        found: list[Release] = []
        problems: list[str] = []
        onions: list[str] = []
        bodies: list = []
        if socks_port:
            bodies, onions = asyncio.run(from_network(socks_port, group))
        keys, fork = rk.newest(rk.votes_of(bodies), kept_keys(media, group), start)
        if fork:
            raise UpdateError("the publisher's key list has forked (two lists with one number): "
                              "no update until you choose whom to trust (UN-RFC 0062 section 3)")
        keep_keys(media, keys, group)
        if pub.is_project:                   # the project's built-in place; others say theirs
            on_github, missed = from_github(args.channel, what, socks_port, product, keys)
            found += on_github
            problems += [f"GitHub {m}" for m in missed]
        if socks_port:
            from . import release_sources as rs
            councils = {b.council: b.body for b in bodies if isinstance(b, rs.CouncilList)}
            bodies = [b for b in bodies if isinstance(b, str)]
            sources = rs.newest(bodies, kept_sources(media, group).to_dict(), keys)
            keep_sources(media, sources, councils.get(sources.moved_to)
                         or kept_council(media, group), group)
            for body in bodies:
                post = parse_release_post(body)
                if post and post[0] == args.channel:
                    try:
                        found.append(check_release(post[1], post[2], args.channel, what, product,
                                                   keys))
                    except UpdateError:
                        continue                 # not signed by a key this channel trusts
            if not bodies:
                problems.append("the network: no node answered, or no release is posted yet")
        if not found:
            raise UpdateError("no signed release found - " + "; ".join(problems or ["nowhere"]))
        for problem in problems:
            print(f"  ({problem})")
        rel = max(found, key=lambda r: version_key(r.version))
    who = "the project key" if rel.signed_by == PROJECT_KEY else "the release key (development)"
    print(f"Newest: {product.label} {rel.version}, signed by {who}")
    if version_key(rel.version) <= version_key(current) and not args.force and not left:
        print("It is up to date.")
        return 3
    if args.check:
        print("An update is available.")
        return 0
    if not _ask(f"Update the stick to {rel.version}? data/ is kept.", args.yes):
        return 1
    with tempfile.TemporaryDirectory(prefix="unseenet-update-") as tmp:
        zip_path = args.zip or Path(tmp) / rel.zip_name
        if not args.zip:
            from . import release_sources as rs
            sources = release_urls(args.channel, rel.zip_name, rel.version,
                                   rs.effective(kept_sources(media, group),
                                                kept_council(media, group)), pub.is_project)
            if socks_port and onions:
                sources += [base + MIRROR_PATH.format(channel=args.channel, name=rel.zip_name)
                            for base in mirrors_with(onions, args.channel, rel.release or rel.version,
                                                     socks_port)]
            for url in sources:
                print(f"Downloading {rel.zip_name} from {urlsplit(url).hostname} ...")
                try:
                    fetch(url, socks_port, zip_path, _progress)
                    print()
                except UpdateError as exc:
                    print(f"\n  {exc}")
                    continue
                if sha256_file(zip_path) == rel.sha256:
                    break
                print("  it does not match the signed checksum: trying the next source")
            else:
                raise UpdateError(f"{rel.zip_name} could not be fetched from any source; "
                                  "nothing was changed")
        if sha256_file(zip_path) != rel.sha256:
            raise UpdateError(f"{zip_path.name} does not match its checksum; nothing was changed")
        _remount_rw(media)
        print("Replacing the system files (do not pull out the stick) ...")
        apply(media, zip_path, product=product)
    print(f"Done: the stick has {product.label} {rel.version}. Your data/ is as it was.")
    if args.reboot and _ask("Restart now to use it?", args.yes):
        import subprocess
        subprocess.run(["reboot"])
    elif args.reboot:
        print("Restart before you use the stick again.")
    return 0


async def _over_tor(args: argparse.Namespace) -> int:
    from .core.tor import TorError, TorProcess
    with tempfile.TemporaryDirectory(prefix="unseenet-update-tor-") as tmp:
        try:
            tor = TorProcess(Path(tmp), TorProcess.find_binary())
            print("Starting Tor ...")
            await tor.start()
        except TorError as exc:
            raise UpdateError(f"Tor: {exc}") from exc
        try:
            return await asyncio.to_thread(run, args, tor.socks_port)
        finally:
            await tor.stop()


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="unseenet-update", description=__doc__.splitlines()[0])
    p.add_argument("--media", type=Path, help="the stick (default: the one this runs from)")
    p.add_argument("--channel", choices=("stable", "dev"), default="stable",
                   help="stable releases (default), or development builds")
    p.add_argument("--product", choices=tuple(PRODUCTS),
                   help="the terminal or the graphical client (default: the terminal one, "
                        "or the graphical one in a folder that has only it)")
    p.add_argument("--zip", type=Path, help="update from this file instead of downloading; "
                   f"{SUMS} and {SIG} must be next to it")
    p.add_argument("--check", action="store_true", help="only say whether there is an update")
    p.add_argument("--force", action="store_true", help="also to the same or an older version")
    p.add_argument("--yes", action="store_true", help="do not ask")
    p.add_argument("--reboot", action="store_true", help="offer to restart afterwards (booted)")
    p.add_argument("--pause", action="store_true", help="wait for Enter at the end (menu)")
    p.add_argument("--no-tor", action="store_true", help="download directly, not over Tor")
    args = p.parse_args(argv)
    args.media = args.media or find_stick()
    if args.media is None or not any((args.media / f).exists() for f in (
            VERSION_FILE, "unseenet.apkovl.tar.gz", "UNSEENET-PORTABLE")):
        sys.exit("No Unseenet stick or portable folder found; give it with --media.")
    try:
        code = run(args, None) if (args.zip or args.no_tor) else asyncio.run(_over_tor(args))
    except UpdateError as exc:
        print(f"Update failed: {exc}", file=sys.stderr)
        code = 2
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        code = 130
    if args.pause:
        try:
            input("\nPress Enter to go back to the menu.")
        except EOFError:
            pass
    sys.exit(code)


if __name__ == "__main__":
    main()
