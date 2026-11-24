"""cartindex -- carts other people publish: `moy install`.

A carts repository publishes built carts as release assets and lists them in
one file, index.json: each cart's id, name, version, runtime, licence, the
assets to download with every file's size and sha256, and any file it needs
that is not in its release (an EXTERNAL file: Doom's WAD), with where to
fetch it and under what licence. The repository writes its own index --
moybyte-org/carts with its scripts/make_index.py, in Moybyte's store format
-- and this reads the fields every such index has, ignoring the rest:

    moy install --index <url|file> --list
    moy install --index <url|file> <id> <carts folder> [--build DIR] [--yes]

INSTALL reads the index (a URL or a local file), downloads the cart's release
asset and every external file it needs, checks each against the size and
sha256 the index gives, and writes the complete cart folder into the
destination directory. A release asset is a STORED zip -- uncompressed, its
files under the cart's folder name: a console installs one as it streams,
cutting out the files it keeps (Moybyte's Get Carts app keeps main.wasm and
only its own chip's module), so a compressed member is refused here too and
a repository finds that out from `moy install`, not from a console. Each
licence is printed before the file it covers is fetched, and an external
file is fetched only once its licence is accepted: at the prompt, or with
--yes. Nothing is written into the destination until every file has been
checked: any size or hash mismatch stops the install and leaves the
destination as it was. An existing cart folder is replaced only with
--force. --asset-dir takes a release asset from a directory instead of
downloading it (still checked against the index); --cache keeps the release
assets and the external files' archives in a directory, by sha256, so a
second card downloads them only once. --build installs a build of your own
instead of the release: the repository's build output directory, whose
dist/<id>/build.json the cart's zip is checked against; the licences and the
external files still come from the index.

It installs what moy runs: a cart whose "runtime" is "lua" or "wasm"
(SPEC.md 15). Any other runtime -- a console's own, such as a Moybyte theme
package -- is refused by name, before anything is fetched; that console's
own installer takes it. A compiled cart's "chips" never refuse it: they name
the chips its asset carries an ahead-of-time module for, beside the portable
main.wasm every host runs.

Paths inside the repository (the licence texts, the cover, the mirrors) are
relative to index.json; everything else is an absolute URL. A cart's cover
is one more file of its release asset.

A MIRROR is a second copy of a release asset served beside the index, and an
asset's optional "mirror" field names it: a path relative to index.json
ending in the asset's name. The asset's "url" stays the canonical copy. A
mirror exists for a browser: a GitHub release download carries no CORS
header, so a page cannot read it, while a Pages site answers every file with
`Access-Control-Allow-Origin: *`. `moy install` fetches the release and
falls back to the mirror.

An EXTERNAL file may have a "mirror" too, of the same shape: a path relative
to index.json where the repository serves the file itself, bare -- for a file
whose licence lets the repository give it away (Doom's shareware WAD, given
away unmodified and for nothing, as id's licence allows). Its "archive" is
still required. `moy install` fetches the bare file first -- no archive to
hold and no inflate -- and the archive when the mirror cannot be had; either
way the file is held to the external's size and sha256, and its licence is
shown and accepted before anything is fetched.

`check_index` holds an index to what this installer reads, the mirror rules
included. A field it does not read is no reason to refuse an index, and the
listing fields (SPEC.md 3.7: description, genre, tags) are shown as a host
reads them.

Python 3.8 or newer, standard library only, like the rest of the CLI.
"""

import argparse
import hashlib
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from moycore.cart import normalize_description, normalize_genre

INDEX_VERSION = 1
RUNTIMES = ("lua", "wasm")      # SPEC.md 15: what moy runs
USER_AGENT = "moy-install/1"
RULE = "=" * 72


class InstallError(Exception):
    pass


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def is_url(ref):
    return urllib.parse.urlsplit(ref).scheme in ("http", "https")


def resolve(base, ref):
    """`ref` (a URL, or a path relative to the index) against the index's
    location `base` (a URL or a local path)."""
    if is_url(ref):
        return ref
    if is_url(base):
        return urllib.parse.urljoin(base, ref)
    if os.path.isabs(ref):
        return ref
    return os.path.join(os.path.dirname(os.path.abspath(base)), *ref.split("/"))


def download(url, limit):
    """The bytes at `url`, refusing more than `limit`."""
    print("  fetching %s" % url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            chunks, got = [], 0
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                got += len(chunk)
                if got > limit:
                    raise InstallError("%s is larger than the index says (%d bytes)"
                                       % (url, limit))
                chunks.append(chunk)
            return b"".join(chunks)
    except urllib.error.HTTPError as exc:
        hint = ""
        if exc.code == 404 and "/releases/download/" in url:
            hint = " (the release may not be published yet)"
        raise InstallError("%s: HTTP %d%s" % (url, exc.code, hint))
    except (urllib.error.URLError, OSError) as exc:
        raise InstallError("%s: %s" % (url, getattr(exc, "reason", exc)))


def read_ref(base, ref, limit):
    """The bytes a reference names: a local file or a download."""
    where = resolve(base, ref)
    if is_url(where):
        return download(where, limit)
    try:
        with open(where, "rb") as f:
            return f.read(limit + 1)
    except OSError as exc:
        raise InstallError("%s: %s" % (where, exc))


def check(data, size, digest, what):
    if len(data) != size:
        raise InstallError("%s is %d bytes; the index says %d. Refusing it."
                           % (what, len(data), size))
    got = sha256(data)
    if got != digest:
        raise InstallError("%s hashes to %s; the index says %s. Refusing it."
                           % (what, got, digest))
    return data


def obtain(what, urls, size, digest, base, asset_dir=None, name=None, cache=None):
    """A file the index names by size and sha256: from `asset_dir`, the cache,
    or the first of `urls` that answers. Refused unless it matches."""
    if asset_dir and name:
        path = os.path.join(asset_dir, name)
        if not os.path.isfile(path):
            raise InstallError("%s is not in %s" % (name, asset_dir))
        print("  using %s" % path)
        with open(path, "rb") as f:
            return check(f.read(size + 1), size, digest, path)
    cached = os.path.join(cache, digest) if cache else None
    if cached and os.path.isfile(cached):
        print("  using the cached copy of %s" % what)
        with open(cached, "rb") as f:
            return check(f.read(size + 1), size, digest, cached)
    errors = []
    for url in urls:
        try:
            data = check(read_ref(base, url, size), size, digest, url)
        except InstallError as exc:
            errors.append(str(exc))
            continue
        if cached:
            os.makedirs(cache, exist_ok=True)
            with open(cached + ".part", "wb") as f:
                f.write(data)
            os.replace(cached + ".part", cached)
        return data
    raise InstallError("could not get %s:\n  %s" % (what, "\n  ".join(errors)))


def show_licence(base, licence, what):
    """Print the licence text the index names for `what`, checked by sha256."""
    text = read_ref(base, licence["url"], licence["size"])
    check(text, licence["size"], licence["sha256"], "the licence for %s" % what)
    print(RULE)
    print("%s -- %s" % (what, licence.get("name") or licence.get("spdx")))
    print(RULE)
    print(text.decode("utf-8").rstrip())
    print(RULE)


def accept(what, assume_yes):
    if assume_yes:
        print("Accepted with --yes: %s is fetched under the licence above." % what)
        return
    if not sys.stdin.isatty():
        raise InstallError("%s is fetched only under the licence above; run "
                           "interactively to accept it, or pass --yes" % what)
    answer = input("Fetch %s under the licence above? [y/N] " % what).strip().lower()
    if answer not in ("y", "yes"):
        raise InstallError("not accepted: %s was not fetched" % what)


def plain_name(name):
    return (bool(name) and name not in (".", "..") and "/" not in name and "\\" not in name
            and "\0" not in name and not name.startswith("."))


def load_index(ref):
    data = read_ref(ref, ref, 1 << 22)
    try:
        index = json.loads(data.decode("utf-8"))
    except ValueError as exc:
        raise InstallError("%s is not JSON: %s" % (ref, exc))
    if not isinstance(index, dict) or index.get("version") != INDEX_VERSION:
        raise InstallError("%s is not a version %d index" % (ref, INDEX_VERSION))
    problems = check_index(index)
    if problems:
        raise InstallError("%s is not a valid index:\n  %s" % (ref, "\n  ".join(problems)))
    return index


# -- the index's shape ---------------------------------------------------------------

def _sha(v):
    return isinstance(v, str) and len(v) == 64 and all(c in "0123456789abcdef" for c in v)


def _sized(ref):
    return (isinstance(ref, dict) and isinstance(ref.get("size"), int)
            and not isinstance(ref.get("size"), bool) and ref["size"] >= 0
            and _sha(ref.get("sha256")))


def _plain(name):
    return isinstance(name, str) and plain_name(name)


def relative_ref(ref):
    """A path relative to index.json: no scheme, not absolute, nothing that
    climbs out of the site (`..`), forward slashes only."""
    return (isinstance(ref, str) and bool(ref) and not ref.startswith("/")
            and "\\" not in ref and urllib.parse.urlsplit(ref).scheme == ""
            and ":" not in ref.split("/")[0]
            and all(seg not in ("", ".", "..") for seg in ref.split("/")))


def check_index(index):
    """What is wrong with `index` as these tools and a console read it, as a
    list of sentences; empty when nothing is."""
    out = []
    if not isinstance(index, dict) or index.get("version") != INDEX_VERSION:
        return ["it is not a version %d index" % INDEX_VERSION]
    carts = index.get("carts")
    if not isinstance(carts, list):
        return ["its carts are not a list"]
    seen = set()
    for n, cart in enumerate(carts):
        if not isinstance(cart, dict):
            out.append("carts[%d] is not an object" % n)
            continue
        cid = cart.get("id")
        where = "cart %r" % cid if isinstance(cid, str) and cid else "carts[%d]" % n
        for key in ("id", "name", "folder", "runtime"):
            if not isinstance(cart.get(key), str) or not cart[key]:
                out.append("%s has no %s" % (where, key))
        if isinstance(cid, str):
            if cid in seen:
                out.append("%s is listed twice" % where)
            seen.add(cid)
        if not isinstance(cart.get("version"), int) or isinstance(cart.get("version"), bool):
            out.append("%s has no integer version" % where)
        folder = cart.get("folder")
        if isinstance(folder, str) and (not _plain(folder) or not folder.endswith(".moy")):
            out.append("%s: its folder %r is not a plain name ending .moy" % (where, folder))
        lic = cart.get("licence")
        if not _sized(lic) or not isinstance(lic.get("url"), str):
            out.append("%s: its licence is not a url with a size and sha256" % where)
        assets = cart.get("assets")
        if not isinstance(assets, list) or not assets:
            out.append("%s has no assets" % where)
            assets = []
        names = set()
        for asset in assets:
            aw = "%s asset %r" % (where, asset.get("name") if isinstance(asset, dict) else asset)
            if not _sized(asset) or not isinstance(asset.get("url"), str) \
                    or not isinstance(asset.get("name"), str):
                out.append("%s is not a name and url with a size and sha256" % aw)
                continue
            files = asset.get("files")
            if not isinstance(files, dict):
                out.append("%s lists no files" % aw)
                files = {}
            for fn, meta in files.items():
                if not _plain(fn) or fn in names or not _sized(meta):
                    out.append("%s: file %r is not a plain name listed once with a size "
                               "and sha256" % (aw, fn))
                names.add(fn)
            if "mirror" in asset:
                mirror = asset["mirror"]
                if not relative_ref(mirror):
                    out.append("%s: its mirror %r is not a path relative to the index"
                               % (aw, mirror))
                elif mirror.rsplit("/", 1)[-1] != asset["name"]:
                    out.append("%s: its mirror %r does not end in the asset's name"
                               % (aw, mirror))
        for ext in cart.get("external") or []:
            ew = "%s external %r" % (where, ext.get("path") if isinstance(ext, dict) else ext)
            arc = ext.get("archive") if isinstance(ext, dict) else None
            if not _sized(ext) or not _plain(ext.get("path")) or ext["path"] in names:
                out.append("%s is not a plain file name with a size and sha256" % ew)
            elif not _sized(ext.get("licence")) or not _sized(arc) \
                    or not isinstance(arc.get("urls"), list) or not arc["urls"] \
                    or not isinstance(arc.get("member"), str):
                out.append("%s needs a licence and an archive (urls, size, sha256, member)"
                           % ew)
            else:
                names.add(ext["path"])
                if "mirror" in ext:
                    mirror = ext["mirror"]
                    if not relative_ref(mirror):
                        out.append("%s: its mirror %r is not a path relative to the index"
                                   % (ew, mirror))
                    elif mirror.rsplit("/", 1)[-1] != ext["path"]:
                        out.append("%s: its mirror %r does not end in the file's name"
                                   % (ew, mirror))
        cover = cart.get("cover")
        if cover is not None and not (_sized(cover) and isinstance(cover.get("url"), str)):
            out.append("%s: its cover is not a url with a size and sha256" % where)
    return out


def unpack(data, cart, asset, staging):
    """The asset's files, each checked against the index, into `staging`."""
    folder = cart["folder"]
    files = asset["files"]
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise InstallError("%s is not a zip: %s" % (asset["name"], exc))
    with z:
        names = set(z.namelist())
        want = {"%s/%s" % (folder, fn) for fn in files}
        if names != want:
            raise InstallError("%s holds %s; the index lists %s. Refusing it."
                               % (asset["name"], sorted(names - want) or "fewer files",
                                  sorted(want - names) or "fewer files"))
        for fn in sorted(files):
            meta = files[fn]
            info = z.getinfo("%s/%s" % (folder, fn))
            if info.compress_type != zipfile.ZIP_STORED:
                raise InstallError("%s/%s is compressed; a release asset is a STORED zip, "
                                   "which a console unpacks as it streams. Refusing it."
                                   % (folder, fn))
            if info.file_size != meta["size"]:
                raise InstallError("%s/%s is not the size the index says" % (folder, fn))
            body = check(z.read("%s/%s" % (folder, fn)), meta["size"], meta["sha256"],
                         "%s/%s" % (folder, fn))
            with open(os.path.join(staging, fn), "wb") as f:
                f.write(body)


def external(base, ext, staging, cache, assume_yes):
    """An external file: its licence, then the file -- from its mirror when the
    index names one, bare, else (or when the mirror cannot be had) its
    archive's member."""
    path = ext["path"]
    show_licence(base, ext["licence"], path)
    accept(path, assume_yes)
    if ext.get("mirror"):
        try:
            body = obtain(path, [ext["mirror"]], ext["size"], ext["sha256"], base,
                          cache=cache)
        except InstallError as exc:
            print("  %s; trying its archive" % exc)
        else:
            with open(os.path.join(staging, path), "wb") as f:
                f.write(body)
            print("  %s: %d bytes, sha256 %s" % (path, len(body), ext["sha256"]))
            return
    arc = ext["archive"]
    data = obtain("the archive holding %s" % path, arc["urls"], arc["size"], arc["sha256"],
                  base, cache=cache)
    if arc["format"] != "tar.gz":
        raise InstallError("%s: archive format %r is not one this installer reads"
                           % (path, arc["format"]))
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        try:
            member = tar.getmember(arc["member"])
        except KeyError:
            raise InstallError("the archive has no %s" % arc["member"])
        if not member.isfile():
            raise InstallError("%s in the archive is not a file" % arc["member"])
        body = tar.extractfile(member).read()
    check(body, ext["size"], ext["sha256"], path)
    with open(os.path.join(staging, path), "wb") as f:
        f.write(body)
    print("  %s: %d bytes, sha256 %s" % (path, len(body), ext["sha256"]))


def own_build(cart, out):
    """`cart` with its release asset replaced by a build of your own:
    the carts repository's build output `out`, whose dist/<id>/ holds the cart's zip and
    the build.json it is checked against. Returns (cart, that directory)."""
    dist = os.path.join(out, "dist", cart["id"])
    path = os.path.join(dist, "build.json")
    try:
        with open(path, encoding="utf-8") as f:
            built = json.load(f)
        asset = built["asset"]
        own = dict(cart, source=built["source"], source_asset=None, assets=[{
            "name": asset["name"], "url": asset["name"], "size": asset["size"],
            "sha256": asset["sha256"], "files": built["files"]}])
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise InstallError("%s is not a build of %s: %s" % (path, cart["id"], exc))
    if built.get("id") != cart["id"]:
        raise InstallError("%s is a build of %r, not %r" % (path, built.get("id"), cart["id"]))
    return own, dist


def install(index, base, cart_id, dest, asset_dir=None, cache=None, force=False,
            assume_yes=False, build=None):
    carts = {c["id"]: c for c in index.get("carts", [])}
    if cart_id not in carts:
        raise InstallError("no cart %r in the index (it has: %s)"
                           % (cart_id, ", ".join(sorted(carts)) or "none"))
    cart = carts[cart_id]
    if cart["runtime"] not in RUNTIMES:
        raise InstallError("%s is a %r cart, and moy runs %s carts (SPEC.md 15); install "
                           "it with the console it is made for" % (
                               cart_id, cart["runtime"], " and ".join(RUNTIMES)))
    if build:
        cart, asset_dir = own_build(cart, build)
    folder = cart["folder"]
    listed = [(fn, meta) for asset in cart["assets"] for fn, meta in asset["files"].items()]
    listed += [(ext["path"], {"size": ext["size"], "sha256": ext["sha256"]})
               for ext in cart.get("external", [])]
    expected = dict(listed)
    if len(expected) != len(listed):
        raise InstallError("the index lists a file of %s twice" % folder)
    for name in [folder] + list(expected):
        if not plain_name(name):
            raise InstallError("the index names %r, which this installer will not write"
                               % name)
    if not os.path.isdir(dest):
        raise InstallError("%s is not a directory" % dest)
    target = os.path.join(dest, folder)
    if os.path.exists(target) and not force:
        raise InstallError("%s already exists; pass --force to replace it" % target)

    print("%s %s -> %s" % (cart["name"], cart["version"], target))
    staging = tempfile.mkdtemp(prefix=".%s." % folder, dir=dest)
    umask = os.umask(0)
    os.umask(umask)
    os.chmod(staging, 0o777 & ~umask)
    try:
        show_licence(base, cart["licence"], folder)
        print("  source: %s" % cart["source"])
        if cart.get("source_asset"):
            print("  complete source as one file: %s" % cart["source_asset"]["url"])
        for asset in cart["assets"]:
            urls = [asset["url"]] + ([asset["mirror"]] if asset.get("mirror") else [])
            data = obtain(asset["name"], urls, asset["size"], asset["sha256"],
                          base, asset_dir=asset_dir, name=asset["name"], cache=cache)
            unpack(data, cart, asset, staging)
            print("  %s: %d bytes, sha256 %s" % (asset["name"], asset["size"],
                                                 asset["sha256"]))
        for ext in cart.get("external", []):
            external(base, ext, staging, cache, assume_yes)
        got = sorted(os.listdir(staging))
        if got != sorted(expected):
            raise InstallError("the folder holds %s, not %s" % (got, sorted(expected)))
        for fn, meta in expected.items():
            with open(os.path.join(staging, fn), "rb") as f:
                check(f.read(), meta["size"], meta["sha256"], "the written %s" % fn)
        if os.path.exists(target):
            shutil.rmtree(target)
        os.rename(staging, target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    print("Installed %s (%d files, every one checked)." % (target, len(expected)))
    return target


def list_carts(index, base=None):
    for cart in index.get("carts", []):
        print("%-10s %-20s version %-4s %-8s %s" % (
            cart["id"], cart["name"], cart["version"], cart["runtime"],
            cart["licence"].get("spdx", "")))
        genre = normalize_genre(cart.get("genre"))
        about = " ".join(w for w in (genre and "[%s]" % genre,
                                     normalize_description(cart.get("description"))) if w)
        if about:
            print("%-10s   %s" % ("", about))
        for ext in cart.get("external", []):
            arc = urllib.parse.urlsplit(ext["archive"]["urls"][0]).netloc
            where = "from %s" % arc
            if ext.get("mirror"):
                at = resolve(base, ext["mirror"]) if base else ext["mirror"]
                host = urllib.parse.urlsplit(at).netloc if is_url(at) else "beside the index"
                where = "from %s, else %s" % (host, arc)
            print("%-10s   needs %s (fetched %s)" % ("", ext["path"], where))
    if not index.get("carts"):
        print("(the index lists no carts)")


def main_install(argv, prog="moy install", default_index=None):
    ap = argparse.ArgumentParser(prog=prog,
                                 description="Install a cart from a carts repository's index.")
    ap.add_argument("cart", nargs="?", help="the cart's id (see --list)")
    ap.add_argument("dest", nargs="?",
                    help="the carts folder to install into, e.g. an SD card's moybyte/carts")
    ap.add_argument("--index", default=default_index,
                    help="the index: a URL or a local file%s"
                    % (" (default %s)" % default_index if default_index else ""))
    ap.add_argument("--list", action="store_true", help="list the index's carts")
    ap.add_argument("--asset-dir", help="take release assets from this directory")
    ap.add_argument("--build", metavar="DIR",
                    help="install your own build instead of the release: the "
                    "repository's build output directory")
    ap.add_argument("--cache", help="keep release assets and external archives here, by sha256")
    ap.add_argument("--force", action="store_true", help="replace an installed cart")
    ap.add_argument("--yes", action="store_true",
                    help="accept the licences of external files without asking")
    args = ap.parse_args(argv)
    if not args.index:
        ap.error("name the carts repository's index with --index <url|file>")
    try:
        index = load_index(args.index)
        if args.list:
            list_carts(index, args.index)
            return 0
        if not args.cart or not args.dest:
            ap.error("name a cart and a destination folder (or pass --list)")
        if args.build and args.asset_dir:
            ap.error("--build takes the cart from your build; --asset-dir from a release")
        install(index, args.index, args.cart, args.dest, asset_dir=args.asset_dir,
                cache=args.cache, force=args.force, assume_yes=args.yes, build=args.build)
    except InstallError as exc:
        print("install: %s" % exc, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("install: interrupted; nothing was written", file=sys.stderr)
        return 130
    return 0
