#!/usr/bin/env python3
"""What a list says about a cart (SPEC.md 3.7): description, genre and tags;
and whether a host runs it at all (SPEC.md 13): its format level; and whose
the names an extension gives are (SPEC.md 10).

  * moycore.Cart reaches the verdict each case in conformance/format.json
    gives: a cart at or below the host's level runs, one above is refused as
    a newer console's (Unsupported), any other format is not a moy cart. So
    does moy-play, when it is built, and the browser player's module, under node,
    on each case at their own level.

  * moycore.Cart reads each the way every host does, on the cases in
    conformance/listing.json: a genre off the list is no genre, a tag off the
    rule is dropped and the rest kept, the ninth tag on is not read, a
    description past 240 bytes is cut on a character boundary, and none of it
    ever refuses the cart.
  * `moy check`'s manifest checks warn on each of those, and on nothing a
    valid manifest says.
  * `moy install` reads the three in an index entry as a host reads them, and
    none of them is a reason to refuse the index.
  * the PICO-8 importer writes the reserved tag `pico8` into the manifest of
    every cart it converts, its one record of the conversion.
  * the examples, which show the fields in use, draw no finding for them.
  * SPEC.md's and GUIDE.md's genre lists, and SPEC.md's three bounds, are
    moycore's.

Run by `make manifest-test`.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)

import cartindex                                              # noqa: E402
import p8_import                                              # noqa: E402
import p8_lua_port                                            # noqa: E402
from moycore import cart as mcart                             # noqa: E402
from moycore import check as mcheck                           # noqa: E402

FAIL = []
PLAYER = os.path.join(os.path.dirname(HERE), "build", "moy-play")
with open(os.path.join(ROOT, "libmoy", "port", "moy_manifest.h"), encoding="utf-8") as _f:
    PLAYER_LEVEL = int(re.search(r"#define MOY_FORMAT_LEVEL (\d+)", _f.read()).group(1))
WEB_CONFORM = os.path.join(ROOT, "libmoy", "port", "wasm", "conform.mjs")
WEB_MODULE = os.path.join(ROOT, "runner", "moy.mjs")


def expect(what, got, want):
    if got != want:
        FAIL.append("%s: wanted %r, got %r" % (what, want, got))


def cart(**fields):
    man = {"format": "moy-1", "title": "T"}
    man.update(fields)
    return mcart.Cart.from_files({"manifest.json": json.dumps(man).encode("utf-8"),
                                  "main.lua": b"function _draw() cls(0) end\n"})


def codes(**fields):
    """The listing findings `moy check` gives a manifest with `fields`."""
    man = {"format": "moy-1", "title": "T"}
    man.update(fields)
    found = []
    mcheck.check_manifest(man, found)
    return [(level, code) for level, code, _ in found
            if code in ("manifest.description", "manifest.genre", "manifest.tags")]


def reading():
    """conformance/listing.json, through moycore.Cart -- what every host reads."""
    with open(os.path.join(ROOT, "conformance", "listing.json"), encoding="utf-8") as f:
        cases = json.load(f)["cases"]
    for case in cases:
        c = cart(**case["manifest"])
        expect(case["name"], (c.description, c.genre, c.tags),
               (case["description"], case["genre"], case["tags"]))
    for g in mcart.GENRES:
        expect("genre %r" % g, cart(genre=g).genre, g)


def formats():
    """conformance/format.json, through moycore.Cart at each case's level."""
    with open(os.path.join(ROOT, "conformance", "format.json"), encoding="utf-8") as f:
        cases = json.load(f)["cases"]
    held = mcart.LEVEL
    try:
        for case in cases:
            mcart.LEVEL = case["level"]
            man = {"title": "T"}
            if case["format"] is not None:
                man["format"] = case["format"]
            try:
                mcart.Cart.from_files({"manifest.json": json.dumps(man).encode("utf-8"),
                                       "main.lua": b"function _draw() cls(0) end\n"})
                got = "runs"
            except mcart.Unsupported:
                got = "newer"
            except mcart.CartError:
                got = "not moy"
            expect("format: " + case["name"], got, case["verdict"])
    finally:
        mcart.LEVEL = held
    expect("the level's format", mcart.FORMAT, "moy-%d" % mcart.LEVEL)


def player_cases():
    """conformance/format.json's runs and newer cases at the players' level."""
    with open(os.path.join(ROOT, "conformance", "format.json"), encoding="utf-8") as f:
        return [c for c in json.load(f)["cases"]
                if c["level"] == PLAYER_LEVEL and c["verdict"] != "not moy"]


def run_players(label, argv, ran, newer):
    """Each player case, as a cart on disk, through argv(cart, out): `ran` and
    `newer` say what a run and a refusal as a newer console's look like in its
    exit status and stderr."""
    tmp = tempfile.mkdtemp()
    try:
        cart = os.path.join(tmp, "c.moy")
        os.mkdir(cart)
        with open(os.path.join(cart, "main.lua"), "w", encoding="utf-8") as f:
            f.write("function _draw() cls(1) end\n")
        for case in player_cases():
            with open(os.path.join(cart, "manifest.json"), "w", encoding="utf-8") as f:
                json.dump({"format": case["format"], "title": "T"}, f)
            r = subprocess.run(argv(cart, os.path.join(tmp, "f.bin")),
                               capture_output=True, text=True)
            got = "newer" if newer(r) else "runs" if ran(r) else \
                "%s exit %d: %s" % (label, r.returncode, r.stderr.strip())
            expect(label + " format: " + case["name"], got, case["verdict"])
    finally:
        shutil.rmtree(tmp)


def player_formats():
    """moy-play: a newer cart exits 2 before a frame, naming SPEC.md 13."""
    if not os.path.isfile(PLAYER):
        print("  skip moy-play is not built (make play): its format check is not run")
        return
    run_players("moy-play", lambda cart, out: [PLAYER, cart, "--dump", out],
                lambda r: r.returncode == 0,
                lambda r: r.returncode == 2 and "SPEC.md 13" in r.stderr)


def web_formats():
    """The browser player's module, through conform.mjs as the conformance
    suite drives it: a newer cart is refused at boot, naming SPEC.md 13,
    with no frame written."""
    node = shutil.which("node")
    if not node or not os.path.isfile(WEB_MODULE):
        print("  skip no node or no runner/: the browser player's format check is not run")
        return
    run_players("browser", lambda cart, out: [node, WEB_CONFORM, cart, out],
                lambda r: r.returncode == 0,
                lambda r: r.returncode == 1 and "SPEC.md 13" in r.stderr)


def checking():
    expect("valid fields", codes(description="Fine.", genre="puzzle",
                                 tags=["pico8", "two-player"]), [])
    expect("unknown genre", codes(genre="shmup"), [("warn", "manifest.genre")])
    expect("long description", codes(description="a" * 241),
           [("warn", "manifest.description")])
    expect("240 bytes", codes(description="a" * 240), [])
    expect("description not a string", codes(description=1),
           [("warn", "manifest.description")])
    expect("tags not an array", codes(tags="pico8"), [("warn", "manifest.tags")])
    expect("a bad tag", codes(tags=["ok", "Not-OK"]), [("warn", "manifest.tags")])
    expect("a repeated tag", codes(tags=["ok", "ok"]), [("warn", "manifest.tags")])
    expect("nine tags", codes(tags=["t%d" % i for i in range(9)]),
           [("warn", "manifest.tags")])
    # Cosmetic: nothing here is ever an error.
    expect("never an error", [lvl for lvl, _ in codes(
        description=3, genre=4, tags=["!"] * 9) if lvl == "error"], [])


def index():
    def problems(**fields):
        entry = {"id": "a", "name": "A", "folder": "a.moy", "runtime": "lua",
                 "version": 1, "licence": {"url": "l", "size": 1, "sha256": "0" * 64},
                 "assets": [{"name": "a.zip", "url": "u", "size": 1, "sha256": "0" * 64,
                             "files": {}}]}
        entry.update(fields)
        return cartindex.check_index({"version": cartindex.INDEX_VERSION,
                                      "carts": [entry]})
    expect("a plain entry", problems(), [])
    expect("an entry with all three",
           problems(description="d", genre="rpg", tags=["pico8"]), [])
    for bad in ({"genre": "shmup"}, {"genre": None}, {"tags": ["A"]}, {"tags": []},
                {"tags": ["a", "a"]}, {"tags": "a"}, {"description": ""},
                {"description": "x" * 241}, {"tags": ["t%d" % i for i in range(9)]}):
        expect("check_index on %r" % bad, problems(**bad), [])


def importer():
    man = p8_lua_port.build_manifest("t")
    expect("build_manifest's tags", man.get("tags"), ["pico8"])
    tmp = tempfile.mkdtemp(prefix="moy-manifest-")
    try:
        out = os.path.join(tmp, "draw.moy")
        p8_lua_port.port_sections(
            p8_import.read_p8(os.path.join(HERE, "p8_draw_only.p8")), out, "draw")
        with open(os.path.join(out, "manifest.json"), encoding="utf-8") as f:
            written = json.load(f)
        expect("the ported manifest's tags", written.get("tags"), ["pico8"])
        expect("the ported manifest's fields", "ported_from" in written, False)
        loaded = mcart.load_cart(out)
        expect("the ported cart read back", loaded.tags, ["pico8"])
        expect("moy check on the ported manifest", codes(**written), [])
    finally:
        shutil.rmtree(tmp)


def examples():
    for name in sorted(os.listdir(os.path.join(ROOT, "examples"))):
        path = os.path.join(ROOT, "examples", name, "manifest.json")
        if not name.endswith(".moy") or not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8") as f:
            man = json.load(f)
        expect("examples/%s" % name, codes(**man), [])


def documents():
    """SPEC.md 3.7's genre table and GUIDE.md's list are moycore's GENRES."""
    import re
    with open(os.path.join(ROOT, "SPEC.md"), encoding="utf-8") as f:
        spec = f.read()
    table = spec.split("**`genre`** is exactly one of:", 1)[1].split("\n\n", 2)[1]
    expect("SPEC.md 3.7's genres", tuple(re.findall(r"^\| `([a-z]+)` \|", table, re.M)),
           mcart.GENRES)
    for said in ("**%d bytes**" % mcart.DESCRIPTION_MAX,
                 "**1 to %d characters" % mcart.TAG_MAX,
                 "at most **%d**" % mcart.TAGS_MAX):
        if said not in spec:
            FAIL.append("SPEC.md 3.7 does not say %r" % said)
    with open(os.path.join(ROOT, "GUIDE.md"), encoding="utf-8") as f:
        guide = f.read()
    listed = guide.split("`genre` is\none of ", 1)[1].split(" — ", 1)[0]
    expect("GUIDE.md's genres", tuple(re.findall(r"`([a-z]+)`", listed)), mcart.GENRES)


def buttons():
    """SPEC.md 7.3's "buttons": a list of the optional buttons, refused
    otherwise; listing it, or reading one past `run`, is format level 4."""
    expect("buttons read", cart(format="moy-4", buttons=["start", "select"]).manifest["buttons"],
           ["start", "select"])
    for bad in ("start", ["start", "home"], [4]):
        try:
            cart(format="moy-4", buttons=bad)
            FAIL.append("buttons %r: loaded, wanted a CartError" % (bad,))
        except mcart.CartError:
            pass

    def found(man, code):
        man = dict({"title": "T"}, **man)
        out = []
        mcheck.check_manifest(man, out)
        mcheck.check_level(man, mcheck.level_used(man, mcheck.code_level(code)), out)
        return sorted(c for _, c, _ in out if c in ("manifest.buttons", "manifest.format"))
    expect("buttons at moy-4", found({"format": "moy-4", "buttons": ["start"]}, ""), [])
    expect("buttons below moy-4", found({"format": "moy-3", "buttons": ["start"]}, ""),
           ["manifest.format"])
    expect("a bad button", found({"format": "moy-4", "buttons": ["home"]}, ""),
           ["manifest.buttons"])
    expect("btn(\"start\") below moy-4",
           found({"format": "moy-1"}, 'if btn("start") then end'), ["manifest.format"])
    expect("menuitem below moy-5",
           found({"format": "moy-4"}, "menuitem(1, 'x', f)"), ["manifest.format"])
    expect("list_files below moy-6",
           found({"format": "moy-5"}, "list_files()"), ["manifest.format"])
    expect("list_files at moy-6", found({"format": "moy-6"}, "list_files()"), [])
    expect("menuitem at moy-5", found({"format": "moy-5"}, "menuitem(1, 'x', f)"), [])
    expect("a cart's own menuitem",
           found({"format": "moy-1"}, "function menuitem(i, l, f) end menuitem(1)"), [])
    expect("btn(\"run\") at moy-1", found({"format": "moy-1"}, 'if btn("run") then end'), [])


def extension_names():
    """An extension's own names (SPEC.md 10): `moy check` warns where a cart
    that requires it takes one for itself, and nowhere else."""
    def found(code, ext="moybyte.world"):
        man = {"title": "T", "extensions": [ext]} if ext else {"title": "T"}
        out = []
        mcheck.check_source(code, man, out)
        return [m.split("`")[1] for v, c, m in out if (v, c) == ("warn", "extensions")]
    taken = "function on(a) end\nstage = 3\nif x then send = 1 end\n"
    expect("a world cart's own names", found(taken), ["on", "send", "stage"])
    expect("the same with no extension", found(taken, None), [])
    expect("the same under another vendor's", found(taken, "other.world"), [])
    fine = ('on("star", "touch", "basket", function(a) end)\n'
            "stage.score = 0\nlocal send = 1\nsend = 2\n"
            "t = {\n  on = true,\n  world = 1 }\nif stage == 3 then t.spawn = 1 end\n"
            "function t.on() end\n-- world = 1\ns = 'spawn = 1'\n")
    expect("names used, not taken", found(fine), [])


def main():
    documents()
    buttons()
    extension_names()
    reading()
    formats()
    player_formats()
    web_formats()
    checking()
    index()
    importer()
    examples()
    for line in FAIL:
        print("manifest: " + line)
    if FAIL:
        return 1
    print("manifest: format levels compared as SPEC.md 13 says; description, genre "
          "and tags read, checked, installed from an index and imported as SPEC.md 3.7 says")
    return 0


if __name__ == "__main__":
    sys.exit(main())
