"""Static checks a cart author can run without owning the hardware.

The gap this closes: today the only way to learn that a cart overruns SPEC.md
1.1's floor, reaches past the SPEC.md 4.1 sandbox, or uses a verb it never
declared, is to run it on the tightest conforming console. Most authors will
never own one. So a cart ships, and the failure surfaces on somebody else's
handheld, which is the worst possible place for it.

Everything here is decidable from the cart's own bytes. Anything that is not --
whether the Lua heap fits at level 7, whether the game is FUN with buttons
alone -- is reported as a signal and labelled as one. A check that guesses and
states its guess as a verdict is worse than no check.

Findings are (level, code, message):
  error  this cart is not conforming; a strict host may refuse it
  warn   it will run, but not everywhere, or not as the author intended
  info   worth knowing
"""

import json
import re

from . import budget
from . import cover as _cover
from . import palette as _palette
from . import wasm as _wasm
from .cart import (FORMAT, VALID_FPS, INPUT_KINDS, ICON_MAX_TILES, CANVAS_SIZES,
                   MANIFEST, SPRITES, MAP, FLAGS, SOUNDS, SOURCES, parse_flags,
                   _text, DESCRIPTION_MAX, GENRES, TAGS_MAX, TAG_MAX, tag_ok, SOUND_NAME_MAX,
                   CLIP_FILES, CLIP_FRAMES, clip_name, LEVEL, format_level,
                   parse_needs, parse_buttons, CartError)
from .sheet import MAP_MAX, TILE_COUNT, SpriteSheet, TileMap, SheetError

# SPEC.md 4.1: the available Lua standard library is EXACTLY base (minus these),
# math, string, table. "This is a maximum, not a suggestion."
# SPEC.md 4.1's removals, and only those. `coroutine` is NOT one of them --
# it is permitted, and unguarded, because it is pure VM with no reach outside
# it; listing it here failed every PICO-8 port, whose shim implements p8's
# cocreate/coresume over exactly this library. `loadfile` is here and not in
# 4.1's prose because libmoy bans it and libmoy is the tiebreaker (SPEC.md 11).
FORBIDDEN_GLOBALS = (
    "io", "os", "debug", "package",
    "load", "loadstring", "loadfile", "dofile", "require", "collectgarbage",
)

# SPEC.md 10 defines NO standard extensions. The two that once lived there are
# core now -- `layers` because 1.1's floor covers a full-screen layer, `view` and
# `background` because a host that cannot honour them does something truthful
# anyway -- and a verb like that never needed declaring. The mechanism stays for
# a capability whose absence a cart cannot be shielded from, so this tuple is
# where a future standard extension lands, and the only place check() learns it.
STANDARD_EXTENSIONS = ()

# The global names an extension gives a cart, for the vendor ones this file
# knows (SPEC.md 10): taken only in a cart that requires the extension.
EXTENSION_NAMES = {"moybyte.world": ("on", "spawn", "send", "stage", "world")}

TOUCH_VERBS = ("touch",)
KEYBOARD_VERBS = ("key", "keyp", "textmode")
BUTTON_VERBS = ("btn", "btnp")


def strip_lua(src):
    """Source with comments and string literals blanked out.

    Crude but sufficient, and deliberately conservative: identifiers inside
    strings must not trip the sandbox scan (a cart printing the word "os" is
    not reaching for the os library), and a false ERROR is far more expensive
    than a missed one -- an author who is told their fine cart is broken stops
    trusting the tool."""
    out = []
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if c == "-" and nxt == "-":
            if src[i + 2:i + 4] == "[[":                # long comment
                end = src.find("]]", i + 4)
                end = n if end < 0 else end + 2
                out.append(" " * (end - i))
                i = end
                continue
            end = src.find("\n", i)
            end = n if end < 0 else end
            out.append(" " * (end - i))
            i = end
            continue
        if c == "[" and nxt == "[":                     # long string
            end = src.find("]]", i + 2)
            end = n if end < 0 else end + 2
            out.append(" " * (end - i))
            i = end
            continue
        if c == '"' or c == "'":
            j = i + 1
            while j < n and src[j] != c:
                j += 2 if src[j] == "\\" else 1
            j = min(j + 1, n)
            out.append(" " * (j - i))
            i = j
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _calls(code, name):
    """Does `code` call the global `name`? Word-boundary match followed by an
    opening paren, so a local variable called `key` is not a keyboard verb."""
    i = 0
    n = len(code)
    ln = len(name)
    while True:
        i = code.find(name, i)
        if i < 0:
            return False
        before = code[i - 1] if i else " "
        after = code[i + ln:i + ln + 1]
        j = i + ln
        while j < n and code[j] in " \t":
            j += 1
        opens = j < n and code[j] in "(\"'{"
        if not (before.isalnum() or before == "_" or before == ".") \
                and not (after.isalnum() or after == "_") and opens:
            return True
        i += ln


def _takes(code, name):
    """Does `code` (strip_lua's) make the global `name` its own: a function of
    that name, or an assignment to it at a statement's start? A field, a
    table's key and a name the cart has as a local somewhere are not that."""
    if re.search(r"\blocal\s+(?:function\s+)?(?:\w+\s*,\s*)*%s\b" % name, code):
        return False
    if re.search(r"\bfunction\s+%s\s*\(" % name, code):
        return True
    for m in re.finditer(r"(?:^|;|\b(?:then|do|else)\b)\s*%s\s*=(?!=)" % name, code, re.M):
        before = code[:m.end()]
        if before.count("{") == before.count("}"):
            return True
    return False


def _touch_slots(code):
    """Does `code` call touch() with an argument other than 0 -- a read that
    may reach slots 1..4 (SPEC.md 7.3)?"""
    i = 0
    while True:
        i = code.find("touch", i)
        if i < 0:
            return False
        before = code[i - 1] if i else " "
        j = i + 5
        i = j
        if before.isalnum() or before in "_.":
            continue
        while j < len(code) and code[j] in " \t":
            j += 1
        if j >= len(code) or code[j] != "(":
            continue
        k = code.find(")", j)
        arg = code[j + 1:k if k >= 0 else len(code)].strip()
        if arg not in ("", "0"):
            return True


# What raises a cart to each level above 1 (SPEC.md 13), as a finding says it.
LEVEL_USES = {2: "needs, or touch slots above 0", 3: "a compiled cart's sfx_part",
              4: "buttons, or a button after run (x y l r select start)",
              5: "menuitem", 6: "list_files"}


def level_used(manifest, code_level):
    """The lowest format level that has everything the cart uses (SPEC.md
    13): `code_level`, what its code reaches -- 2 when it reads touch slots
    above 0 or a compiled cart imports `touch`, 3 when a compiled cart
    imports `sfx_part`, 5 for `menuitem`, 6 for `list_files` -- at least 2 for `needs` and 4 for
    `buttons`."""
    return max(code_level, 2 if manifest.get("needs") is not None else 1,
               4 if manifest.get("buttons") is not None else 1)


def _pad_buttons(code):
    """Does `code` name one of the buttons after `run` as a string, as
    btn("start") does (SPEC.md 7.3)?"""
    from .cart import PAD_BUTTONS
    return any(q + b + q in code for b in PAD_BUTTONS for q in ('"', "'"))


def _uses_menuitem(code):
    """Does `code` call the console's menuitem (SPEC.md 9)? A cart that defines
    a function of that name, as a converted PICO-8 cart's shim does, calls its
    own."""
    return "function menuitem" not in code and _calls(code, "menuitem")


def code_level(code):
    """The level a Lua cart's code reaches (SPEC.md 13)."""
    return (6 if _calls(code, "list_files") and "function list_files" not in code
            else 5 if _uses_menuitem(code) else 4 if _pad_buttons(code)
            else 2 if _touch_slots(code) else 1)


def wasm_level(names):
    """The level a compiled cart's "moy" imports reach (SPEC.md 13, 16.3)."""
    return 6 if "list_files" in names else 3 if "sfx_part" in names else 2 if "touch" in names else 1


def check_level(manifest, code_level, findings):
    """The declared level against the one the cart uses (SPEC.md 13)."""
    have = format_level(manifest.get("format"))
    if have is None or have > LEVEL:
        return
    want = level_used(manifest, code_level)
    if have < want:
        findings.append(("error", "manifest.format",
                         'format is "moy-%d" but the cart uses level %d (%s): it must '
                         'be "moy-%d", or a level-%d console runs it without them '
                         "(SPEC.md 13)" % (have, want, LEVEL_USES[want], want, have)))
    elif have > want:
        findings.append(("warn", "manifest.format",
                         'format is "moy-%d" but the cart uses nothing past level %d; '
                         '"moy-%d" runs on more consoles (SPEC.md 13)' % (have, want, want)))


def check_manifest(manifest, findings):
    level = format_level(manifest.get("format"))
    if level is None or level > LEVEL:
        findings.append(("error", "manifest.format",
                         'format is %r; it must be "moy-1" up to "%s", the level '
                         "the cart needs (SPEC.md 3.1, 13)"
                         % (manifest.get("format"), FORMAT)))
    try:
        parse_needs(manifest)
    except CartError as exc:
        findings.append(("error", "manifest.needs", str(exc)))
    try:
        parse_buttons(manifest)
    except CartError as exc:
        findings.append(("error", "manifest.buttons", str(exc)))
    if not manifest.get("title"):
        findings.append(("error", "manifest.title",
                         "title is required (SPEC.md 3.1)"))
    fps = manifest.get("fps", 30)
    if fps not in VALID_FPS and fps != "free":
        findings.append(("error", "manifest.fps",
                         'fps is %r; SPEC.md 5 allows 30, 60 or "free"' % (fps,)))
    rt = manifest.get("runtime")
    if rt is not None and rt not in ("lua", "wasm"):
        findings.append(("warn", "manifest.runtime",
                         'runtime is "%s"; SPEC.md 15 defines "lua" and "wasm", so this '
                         "cart is non-portable by construction and every other console "
                         "will refuse it cleanly" % rt))
    kinds = manifest.get("input")
    if kinds is not None:
        if not isinstance(kinds, (list, tuple)):
            findings.append(("warn", "manifest.input",
                             "input should be an array of %s" % ", ".join(INPUT_KINDS)))
        else:
            for k in kinds:
                if k not in INPUT_KINDS:
                    findings.append(("warn", "manifest.input",
                                     "unknown input kind %r (hosts ignore it)" % (k,)))
    pal = manifest.get("palette")
    if pal is not None:
        try:
            _palette.parse(pal)
        except Exception as exc:
            findings.append(("error", "manifest.palette", str(exc)))
    icon = manifest.get("icon")
    if icon is not None:
        ok = False
        try:
            if isinstance(icon, (list, tuple)) and len(icon) == 3:
                t, w, h = int(icon[0]), int(icon[1]), int(icon[2])
                ok = 1 <= w <= ICON_MAX_TILES and 1 <= h <= ICON_MAX_TILES \
                    and 0 <= t < TILE_COUNT
            else:
                t = int(icon)
                ok = 0 <= t < TILE_COUNT
        except (TypeError, ValueError):
            ok = False
        if not ok:
            findings.append(("warn", "manifest.icon",
                             "icon is out of range and will be ignored; the host will "
                             "pick a picture for you (SPEC.md 3.4)"))
    check_listing(manifest, findings)


def check_listing(manifest, findings):
    """SPEC.md 3.7's description, genre and tags. Cosmetic, so a value outside
    its rule is a warning: every host reads it as absent (or cut), and the cart
    still runs."""
    desc = manifest.get("description")
    if desc is not None:
        if not isinstance(desc, str):
            findings.append(("warn", "manifest.description",
                             "description is not a string, so every host ignores it "
                             "(SPEC.md 3.7)"))
        elif len(desc.encode("utf-8")) > DESCRIPTION_MAX:
            findings.append(("warn", "manifest.description",
                             "description is %d bytes; a host reads the first %d and "
                             "drops the rest (SPEC.md 3.7)"
                             % (len(desc.encode("utf-8")), DESCRIPTION_MAX)))
    genre = manifest.get("genre")
    if genre is not None and genre not in GENRES:
        findings.append(("warn", "manifest.genre",
                         "genre %r is not one of %s, so every host treats the cart as "
                         "having none (SPEC.md 3.7)" % (genre, ", ".join(GENRES))))
    tags = manifest.get("tags")
    if tags is None:
        return findings
    if not isinstance(tags, list):
        findings.append(("warn", "manifest.tags",
                         "tags is not an array, so every host ignores it (SPEC.md 3.7)"))
        return findings
    if len(tags) > TAGS_MAX:
        findings.append(("warn", "manifest.tags",
                         "%d tags; a host reads the first %d (SPEC.md 3.7)"
                         % (len(tags), TAGS_MAX)))
    seen = []
    for tag in tags:
        if not tag_ok(tag):
            findings.append(("warn", "manifest.tags",
                             "tag %r is not 1 to %d of a-z, 0-9 and '-', so every host "
                             "ignores it (SPEC.md 3.7)" % (tag, TAG_MAX)))
        elif tag in seen:
            findings.append(("warn", "manifest.tags", "tags lists %r twice" % tag))
        else:
            seen.append(tag)
    return findings


# SPEC.md 9.1, 16.12: a writable path is at most this many bytes.
WRITABLE_PATH_MAX = 64


def _path_ok(path):
    """SPEC.md 16.6's path rule: bytes, '/'-separated, every segment non-empty
    and neither "." nor "..", no backslash and no NUL."""
    return bool(path) and "\\" not in path and "\0" not in path \
        and all(seg not in ("", ".", "..") for seg in path.split("/"))


def check_writable(manifest, findings):
    """SPEC.md 16.12's `writable`, a Lua cart's and a compiled cart's alike
    (SPEC.md 9.1): an array of paths, each at most 64 bytes, a folder ending
    in '/'. An entry that breaks the rule declares nothing on any host, which
    is worth an error."""
    w = manifest.get("writable")
    if w is None:
        return findings
    if not isinstance(w, list):
        findings.append(("error", "manifest.writable",
                         "writable must be an array of paths (SPEC.md 16.12)"))
        return findings
    seen = set()
    for entry in w:
        if not isinstance(entry, str):
            findings.append(("error", "manifest.writable",
                             "writable entry %r is not a path" % (entry,)))
            continue
        body = entry[:-1] if entry.endswith("/") else entry
        if len(entry.encode("utf-8")) > WRITABLE_PATH_MAX or not _path_ok(body):
            findings.append(("error", "manifest.writable",
                             "writable entry %r is not a path of at most %d bytes under "
                             "SPEC.md 16.6's rule, so it declares nothing (SPEC.md 16.12)"
                             % (entry, WRITABLE_PATH_MAX)))
        elif entry in seen:
            findings.append(("warn", "manifest.writable",
                             "writable lists %r twice" % entry))
        seen.add(entry)
    return findings


def check_source(source, manifest, findings):
    code = strip_lua(source)

    for name in FORBIDDEN_GLOBALS:
        if _calls(code, name) or (name in ("io", "os", "debug", "package")
                                  and (name + ".") in code):
            findings.append(("error", "sandbox",
                             "the cart reaches for `%s`, which SPEC.md 4.1 puts outside "
                             "the sandbox; this must fail on every conforming host" % name))

    declared = manifest.get("extensions") or []
    for ext in declared:
        if ext in STANDARD_EXTENSIONS:
            continue
        if "." in ext:
            # The deliberate trade SPEC.md 10 allows: one console runs this cart
            # and the rest refuse it by name, which is the honest failure.
            findings.append(("info", "extensions",
                             '"%s" is a vendor extension, so this cart is '
                             "non-portable by construction -- only that console "
                             "runs it (SPEC.md 10)" % ext))
            for name in EXTENSION_NAMES.get(ext, ()):
                if _takes(code, name):
                    findings.append(("warn", "extensions",
                                     "the cart makes a global `%s` of its own over the one "
                                     '"%s" gives it; give yours another name'
                                     % (name, ext)))
        else:
            findings.append(("error", "extensions",
                             '"%s" is not a standard extension -- SPEC.md 10 '
                             "defines none, so EVERY conforming host refuses this "
                             "cart. If it is a console's own, namespace it "
                             "vendor.feature; if it named a verb that is core now "
                             "(layers, view, background), just drop it" % ext))

    # No finding for SPEC.md 6.1's tri/trib/sspr/tline: they were provisional
    # through 0.2 and are core as of 0.3, so warning on them would warn on an
    # ordinary verb. The batch verbs that once sat beside them were deleted
    # outright (6.1 records the measurements), so a cart calling one of THOSE
    # names an unknown verb, which the check above already reports.

    # Declared input vs what the script actually reads. Advisory in both
    # directions -- SPEC.md 7.3 makes the field a hint for drawing soft
    # controls, never a requirement.
    kinds = manifest.get("input")
    needs = manifest.get("needs")
    slots = _touch_slots(code)
    check_level(manifest, code_level(code), findings)
    if slots and not needs:
        findings.append(("warn", "needs",
                         "reads touch slots above 0 but declares no \"needs\": a host "
                         "with one pointer answers nil there, so the cart must play "
                         "without them; if it cannot, declare \"needs\": "
                         "{\"touch\": N} (SPEC.md 7.3)"))
    uses_touch = any(_calls(code, v) for v in TOUCH_VERBS)
    uses_kbd = any(_calls(code, v) for v in KEYBOARD_VERBS)
    uses_btn = any(_calls(code, v) for v in BUTTON_VERBS)
    if isinstance(kinds, (list, tuple)):
        if uses_touch and "touch" not in kinds:
            findings.append(("warn", "input", "calls touch() but does not list \"touch\""))
        if uses_kbd and "keyboard" not in kinds:
            findings.append(("warn", "input", "reads the keyboard but does not list \"keyboard\""))
        if uses_btn and "buttons" not in kinds:
            findings.append(("warn", "input", "reads buttons but does not list \"buttons\""))
        if "touch" in kinds and not uses_touch:
            findings.append(("info", "input",
                             'lists "touch" but never calls touch(); a host may draw soft '
                             "controls this cart does not need"))

    # SPEC.md 7.3: "A cart MUST be playable with buttons alone."  Not decidable
    # -- but a cart that never reads a button at all cannot be, and that IS.
    if (uses_touch or uses_kbd) and not uses_btn and not needs:
        findings.append(("error", "buttons-alone",
                         "the cart reads touch/keyboard but never reads a button, so it "
                         "cannot be played on a six-button device; SPEC.md 7.3 makes that "
                         "non-conforming (touch and keyboard are enhancements) unless "
                         "its \"needs\" says what it cannot be played without"))

    if _calls(code, "textmode") and not _calls(code, "quit"):
        findings.append(("error", "textmode",
                         "calls textmode() but never quit(); while a cart holds text mode "
                         "the host's own exit gesture may be unreachable, so SPEC.md 7.3 "
                         "requires such a cart to offer its own exit"))


def check_cart(cart, files=None, findings=None):
    """Every static check, against a loaded Cart.

    `files` is the raw {name: bytes} map when available, which lets the size
    report be about the real file rather than a re-serialization."""
    findings = [] if findings is None else findings
    check_manifest(cart.manifest, findings)
    check_writable(cart.manifest, findings)
    # Every script, not just the authored one: SPEC.md 4 runs them all, so a
    # prologue that reaches past the sandbox is the cart reaching past it.
    check_source("\n".join(text for _, text in cart.sources), cart.manifest,
                 findings)

    check_assets(cart.sheet, cart.tilemap, findings)
    check_sounds(cart.sounds, findings, files)

    if files:
        check_cover(files, findings)
        total = 0
        for name in files:
            total += len(files[name])
        code = sum(len(text.encode("utf-8")) for _, text in cart.sources)
        findings.append(("info", "size",
                         "cart is %s across %d files (%s of Lua in %d script%s)"
                         % (budget.human(total), len(files), budget.human(code),
                            len(cart.sources),
                            "" if len(cart.sources) == 1 else "s")))
        cw, ch = cart.canvas_size
        findings.append(("info", "budget",
                         "fixed allocations: framebuffer %s, sheet %s, map %s of %s; "
                         "cart heap %s is runtime and not decidable from here"
                         % (budget.human(cw * ch),
                            budget.human(budget.SPRITE_SHEET),
                            budget.human(budget.tilemap_bytes(cart.tilemap)),
                            budget.human(budget.TILEMAP),
                            budget.human(budget.CART_HEAP))))
    return findings


def check_assets(sheet, tm, findings):
    """The sheet and map checks every runtime's cart shares."""
    if tm.w > MAP_MAX or tm.h > MAP_MAX:
        findings.append(("error", "map.size",
                         "map is %dx%d; SPEC.md 3.3 caps each dimension at %d and a host "
                         "MUST reject a larger one rather than allocate past its budget"
                         % (tm.w, tm.h, MAP_MAX)))
    elif not budget.fits(tm.w, tm.h):
        findings.append(("error", "map.size",
                         "map is %dx%d = %s, past the %s the host reserved (SPEC.md 1.1)"
                         % (tm.w, tm.h, budget.human(tm.w * tm.h),
                            budget.human(budget.TILEMAP_EXACT))))

    # A map cell naming a tile the sheet does not carry draws blank. Legal
    # (SPEC.md 3.2: a short sheet leaves the rest blank) but almost always a
    # mistake, so it is worth saying.
    if not sheet.is_blank():
        highest = -1
        for c in tm.cells:
            if c - 1 > highest:
                highest = c - 1
        if highest >= sheet.count:
            findings.append(("warn", "map.tiles",
                             "the map places tile %d but the sheet holds %d; those cells "
                             "draw blank" % (highest, sheet.count)))
    return findings


def check_sounds(bank, findings, files=None):
    """SPEC.md 8.1: an sfx `name` outside the rule is a warning, never an
    error -- a host ignores or cuts it and plays the cart. So is a clip a
    host plays silent or cut (8.4): a bad file name, a ninth file, and, when
    `files` is the cart's {name: bytes}, a missing file or one past 2 s."""
    sfx = bank.get("sfx") if isinstance(bank, dict) else None
    clips = []
    for i, entry in enumerate(sfx if isinstance(sfx, list) else []):
        if isinstance(entry, dict) and "clip" in entry:
            name = clip_name(entry)
            if name is None:
                findings.append(("warn", "sounds.clip",
                                 "sfx %d: clip %r is not a file name SPEC.md 8.4 allows, "
                                 "so it plays silent" % (i, entry["clip"])))
            elif name not in clips:
                clips.append(name)
                if len(clips) > CLIP_FILES:
                    findings.append(("warn", "sounds.clip",
                                     "sfx %d: %s is clip file %d; a cart carries at most %d "
                                     "and the rest play silent (SPEC.md 8.4)"
                                     % (i, name, len(clips), CLIP_FILES)))
                elif files is not None and name not in files:
                    findings.append(("warn", "sounds.clip",
                                     "sfx %d: the cart has no %s, so it plays silent" % (i, name)))
                elif files is not None and len(files[name]) // 2 > CLIP_FRAMES:
                    findings.append(("warn", "sounds.clip",
                                     "sfx %d: %s is %.2f s; hosts play its first 2 (SPEC.md 8.4)"
                                     % (i, name, len(files[name]) / 2.0 / 11025)))
        if isinstance(entry, dict) and "clip" not in entry:
            check_chords(i, entry.get("steps"), findings)
        if not isinstance(entry, dict) or "name" not in entry:
            continue
        name = entry["name"]
        if not isinstance(name, str):
            findings.append(("warn", "sounds.name",
                             "sfx %d: name is not a string, so hosts will ignore it" % i))
        elif len(name) > SOUND_NAME_MAX:
            findings.append(("warn", "sounds.name",
                             "sfx %d: name is %d characters; hosts cut it to %d (SPEC.md 8.1)"
                             % (i, len(name), SOUND_NAME_MAX)))
    return findings


def check_chords(i, steps, findings):
    """SPEC.md 8.1's chord step: an interval outside 0-15 is no voice, and an
    arpeggio on a chord step is ignored -- warnings, the cart still plays."""
    for k, st in enumerate(steps if isinstance(steps, list) else []):
        if not isinstance(st, list) or len(st) < 5:
            continue
        ivs = st[4:6]
        bad = [iv for iv in ivs
               if not (isinstance(iv, int) and not isinstance(iv, bool) and 0 <= iv <= 15)]
        if bad:
            findings.append(("warn", "sounds.chord",
                             "sfx %d step %d: interval %r is outside 0-15, so it is no voice "
                             "(SPEC.md 8.1)" % (i, k, bad[0])))
        if st[3] in (6, 7) and any(isinstance(iv, int) and 0 < iv <= 15 for iv in ivs):
            findings.append(("warn", "sounds.chord",
                             "sfx %d step %d: an arpeggio on a chord step is ignored "
                             "(SPEC.md 8.1)" % (i, k)))
    return findings


def check_cover(files, findings):
    """SPEC.md 3.6: a cover outside the profile is a warning, never an error --
    a host ignores it and runs the cart."""
    data = files.get(_cover.NAME)
    if data is None:
        return findings
    why = _cover.problem(data)
    if why:
        findings.append(("warn", "cover",
                         "%s is outside SPEC.md 3.6's profile, so hosts will ignore it: "
                         "%s. `moy build` rewrites it into the profile"
                         % (_cover.NAME, why)))
    else:
        indexed = data[25] == 3
        findings.append(("info", "cover", "%s: %dx%d %s, %s"
                         % (_cover.NAME, _cover.SIZE, _cover.SIZE,
                            "indexed" if indexed else "RGB", budget.human(len(data)))))
    return findings


def check_wasm_files(files, findings=None):
    """Every static check of a `"runtime": "wasm"` cart, from its raw
    {name: bytes} (SPEC.md 16). A module cannot be loaded into
    a Cart -- its main is not text -- so this reads the manifest and the
    assets itself, and hands the module to moycore.wasm."""
    findings = [] if findings is None else findings
    try:
        manifest = json.loads(_text(files[MANIFEST]))
    except (KeyError, ValueError) as exc:
        findings.append(("error", "manifest", "no readable %s: %s" % (MANIFEST, exc)))
        return findings
    if not isinstance(manifest, dict):
        findings.append(("error", "manifest", "%s must be a JSON object" % MANIFEST))
        return findings
    check_manifest(manifest, findings)
    check_writable(manifest, findings)
    findings.append(("info", "manifest.runtime",
                     'runtime "wasm" is SPEC.md 16, an optional binding: a console '
                     "without it refuses this cart cleanly"))

    cv = manifest.get("canvas")
    if cv is not None and cv not in CANVAS_SIZES:
        findings.append(("error", "manifest.canvas",
                         "canvas %r is not one of %s (SPEC.md 1)"
                         % (cv, ", ".join(CANVAS_SIZES))))
    if SOURCES in manifest:
        findings.append(("error", "manifest.sources",
                         'a wasm cart is one module, so "sources" does not apply; '
                         "remove it"))

    main = manifest.get("main") or "main.wasm"
    if main not in files:
        findings.append(("error", "manifest.main",
                         "main %r is not in the cart" % main))
    else:
        _wasm.check_module(files[main], manifest, findings)
        try:
            imports = _wasm.parse(files[main])["imports"]
        except _wasm.ModuleError:
            imports = []
        check_level(manifest, wasm_level({n for m, n, _, _ in imports
                                          if m == _wasm.IMPORT_MODULE}), findings)

    sheet, tm = SpriteSheet(), TileMap()
    try:
        if SPRITES in files:
            sheet = SpriteSheet.from_hex(_text(files[SPRITES]))
        if MAP in files:
            tm = TileMap.from_hex(_text(files[MAP]))
        if FLAGS in files:
            parse_flags(_text(files[FLAGS]))
        if SOUNDS in files:
            check_sounds(json.loads(_text(files[SOUNDS])), findings, files)
    except (SheetError, ValueError) as exc:
        findings.append(("error", "assets", str(exc)))
    check_assets(sheet, tm, findings)
    check_cover(files, findings)

    total = 0
    for name in files:
        total += len(files[name])
    findings.append(("info", "size", "cart is %s across %d files (module %s)"
                     % (budget.human(total), len(files),
                        budget.human(len(files.get(main, b""))))))
    return findings


def worst(findings):
    for level in ("error", "warn"):
        for f in findings:
            if f[0] == level:
                return level
    return "ok"
