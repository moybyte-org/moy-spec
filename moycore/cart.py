"""The cart (SPEC.md 3).

A cart is a folder: manifest.json and main.lua required, sprites.moygfx,
map.moymap, sounds.json and config.json optional, plus any further scripts the
manifest's `sources` lists (SPEC.md 4). How the folder TRAVELS -- a zip, a git
clone, a directory on an SD card -- is packaging, and the spec says nothing
about it.

So neither does the loader. `Cart.from_files` takes a plain {name: bytes} map,
which is what a host has whether it read a directory, unpacked an archive or
fetched the whole thing over HTTP. `load_cart` is the convenience wrapper for
hosts that do have a filesystem.

Two failure modes, kept strictly apart, because SPEC.md 3.4 draws the line and
getting it backwards is how a catalogue develops holes:

  * CAPABILITY fields refuse. An unimplemented `runtime` or `extensions` entry
    means this console cannot run this cart, and saying so is the only honest
    outcome -- running it anyway reports a syntax error in the author's code
    for what is actually a host limitation.
  * COSMETIC fields degrade. A malformed `icon` costs the cart its picture and
    nothing else. A cart with a bad icon is still a perfectly good cart.
"""

import json

from . import palette as _palette
from .sheet import SpriteSheet, TileMap, SheetError

LEVEL = 5                    # the format level this console implements (SPEC.md 13)
FORMAT = "moy-%d" % LEVEL
DEFAULT_MAIN = "main.lua"
DEFAULT_FPS = 30
VALID_FPS = (30, 60)
INPUT_KINDS = ("buttons", "touch", "keyboard")
NEEDS = {"touch": (1, 5)}    # what `needs` may ask, and the counts it may ask (SPEC.md 7.3)
CANVAS_SIZES = ("320x240", "160x120", "128x128")
ICON_MAX_TILES = 4

MANIFEST = "manifest.json"
SPRITES = "sprites.moygfx"
MAP = "map.moymap"
FLAGS = "flags.moyflags"
SOUNDS = "sounds.json"
CONFIG = "config.json"
SOURCES = "sources"          # a manifest field, not a file (SPEC.md 4)


def format_level(fmt):
    """The level a manifest's `format` names (SPEC.md 13) -- "moy-" and a
    decimal integer from 1, no sign, no leading zero -- or None when it names
    none."""
    if not isinstance(fmt, str) or not fmt.startswith("moy-"):
        return None
    digits = fmt[4:]
    if not digits.isdigit() or not digits.isascii() or digits[0] == "0":
        return None
    return int(digits)


def parse_needs(manifest):
    """The manifest's `needs` (SPEC.md 7.3) as a dict, {} when it has none.
    Raises CartError, the author's error named, for a `needs` that is not a
    map of a known group to a count in its bounds, or names a group `input`
    does not list."""
    v = manifest.get("needs")
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise CartError('manifest "needs" must be a map, {"touch": 2} (SPEC.md 7.3)')
    kinds = manifest.get("input")
    for k, n in v.items():
        if k not in NEEDS:
            raise CartError('manifest "needs" names %r; the groups it may name are: %s '
                            "(SPEC.md 7.3)" % (k, ", ".join(NEEDS)))
        lo, hi = NEEDS[k]
        if isinstance(n, bool) or not isinstance(n, int) or not lo <= n <= hi:
            raise CartError('manifest "needs" asks %r of "%s"; it takes a whole number '
                            "from %d to %d (SPEC.md 7.3)" % (n, k, lo, hi))
        if not isinstance(kinds, (list, tuple)) or k not in kinds:
            raise CartError('manifest "needs" names "%s" but "input" does not list it '
                            "(SPEC.md 7.3)" % k)
    return dict(v)


# The optional buttons a cart may list in "buttons" (SPEC.md 7.3).
OPTIONAL_BUTTONS = ("run", "x", "y", "l", "r", "select", "start")
# The buttons after `run`, which a format level 4 cart reads (SPEC.md 13).
PAD_BUTTONS = OPTIONAL_BUTTONS[1:]


def parse_buttons(manifest):
    """The manifest's `buttons` (SPEC.md 7.3) as a tuple, () when it has none.
    Raises CartError, the author's error named, for one that is not a list of
    the optional buttons."""
    v = manifest.get("buttons")
    if v is None:
        return ()
    if not isinstance(v, (list, tuple)) or not all(isinstance(b, str) for b in v):
        raise CartError('manifest "buttons" must be a list of names, ["start", "select"] '
                        "(SPEC.md 7.3)")
    for b in v:
        if b not in OPTIONAL_BUTTONS:
            raise CartError('manifest "buttons" names %r; the buttons it may name are: %s '
                            "(SPEC.md 7.3)" % (b, ", ".join(OPTIONAL_BUTTONS)))
    return tuple(v)


def needs_unmet(needs, touches):
    """Why a host with `touches` contacts at once (0 or None: no pointer)
    cannot play a cart that `needs` them, as a sentence, or None when it can."""
    n = needs.get("touch")
    have = touches or 0
    if not n or have >= n:
        return None
    if have == 0:
        return "this cart needs a touch screen; this console has no pointer"
    return ("this cart needs %d touches at once; this console has %d"
            % (n, have))


class CartError(Exception):
    """The cart cannot be loaded. The message is meant to be shown to a person."""


class Unsupported(CartError):
    """The cart is well-formed but this host cannot run it -- an unimplemented
    `runtime` (SPEC.md 15) or `extensions` entry (SPEC.md 10). A distinct type
    because a host should say "this console can't run this" rather than "this
    cart is broken"; they are different sentences to a player."""


def _text(blob):
    if isinstance(blob, bytes) or isinstance(blob, bytearray):
        return bytes(blob).decode("utf-8")
    return blob


def _normalize_icon(value, tile_count):
    """A manifest `icon` -> (tile, w, h), or None.

    Accepts a bare tile id (1x1) or [tile, w, h]. Never raises: an icon outside
    1-4 tiles, or naming tiles past the sheet, is IGNORED and the host draws
    whatever it likes. The bound is what makes the field safe to honour -- a
    launcher decodes many icons at once and an unbounded block would let one
    cart name the whole sheet."""
    if value is None:
        return None
    try:
        if isinstance(value, (list, tuple)):
            if len(value) == 1:
                tile, w, h = int(value[0]), 1, 1
            elif len(value) == 3:
                tile, w, h = int(value[0]), int(value[1]), int(value[2])
            else:
                return None
        else:
            tile, w, h = int(value), 1, 1
    except (TypeError, ValueError):
        return None
    if not (1 <= w <= ICON_MAX_TILES and 1 <= h <= ICON_MAX_TILES):
        return None
    if tile < 0 or tile >= tile_count:
        return None
    return (tile, w, h)


# SPEC.md 3.7: what a list says about a cart. All three are cosmetic, so each
# reader below degrades a value outside its rule to absent and never raises.
DESCRIPTION_MAX = 240        # bytes of UTF-8
GENRES = ("action", "adventure", "arcade", "music", "platformer", "puzzle",
          "racing", "rpg", "shooter", "sports", "strategy", "toy")
TAGS_MAX = 8
TAG_MAX = 16                 # characters, each one byte
TAG_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789-"
RESERVED_TAGS = ("pico8",)   # converted from PICO-8


def normalize_description(value):
    """A manifest `description` as a host reads it, or None: its first
    DESCRIPTION_MAX bytes, ending on a character boundary, with control
    characters drawn as spaces. Not a string, or nothing but spaces, is
    absent."""
    if not isinstance(value, str):
        return None
    text = value
    raw = text.encode("utf-8")
    if len(raw) > DESCRIPTION_MAX:
        raw = raw[:DESCRIPTION_MAX]
        lead = len(raw) - 1
        while lead > 0 and (raw[lead] & 0xC0) == 0x80:
            lead -= 1
        b = raw[lead]
        need = 4 if b >= 0xF0 else 3 if b >= 0xE0 else 2 if b >= 0xC0 else 1
        if len(raw) - lead < need:                   # the cut split a character
            raw = raw[:lead]
        text = raw.decode("utf-8")
    text = "".join(" " if ord(c) < 32 or ord(c) == 127 else c for c in text).strip()
    return text or None


# SPEC.md 8.1: an SFX's optional label. It never changes playback, so a
# reader degrades a value outside the rule and never raises.
SOUND_NAME_MAX = 24          # characters


def sound_name(entry):
    """An sfx entry's `name` as a host reads it, or None: absent or not a
    string is no name, one past SOUND_NAME_MAX characters is cut to it."""
    if not isinstance(entry, dict):
        return None
    value = entry.get("name")
    return value[:SOUND_NAME_MAX] if isinstance(value, str) else None


# SPEC.md 8.4: a clip, an SFX that is a recording the cart carries.
CLIP_RATE = 11025            # Hz, signed 16-bit little-endian mono
CLIP_FRAMES = 22050          # at most 2 seconds play
CLIP_FILES = 8               # clip files a cart may carry
CLIP_NAME_MAX = 24           # bytes in the file's name


def clip_name(entry):
    """The file an sfx entry's `clip` names, or None: no clip, or a name past
    SPEC.md 8.4's rule (the entry is then a silent clip)."""
    if not isinstance(entry, dict):
        return None
    value = entry.get("clip")
    if not isinstance(value, str) or not value.endswith(".pcm"):
        return None
    stem = value[:-4]
    if not stem or len(value) > CLIP_NAME_MAX:
        return None
    for c in stem:
        if not ("a" <= c <= "z" or "0" <= c <= "9" or c in "_-"):
            return None
    return value


def clip_files(bank):
    """The distinct clip files a bank names, in first-named order, at most
    CLIP_FILES of them: what a host loads (libmoy's moy_bank_clips)."""
    out = []
    sfx = bank.get("sfx") if isinstance(bank, dict) else None
    for entry in sfx if isinstance(sfx, list) else ():
        name = clip_name(entry)
        if name is not None and name not in out:
            if len(out) >= CLIP_FILES:
                break
            out.append(name)
    return out


def normalize_genre(value):
    """A manifest `genre`, or None when it is not exactly one of GENRES."""
    return value if isinstance(value, str) and value in GENRES else None


def tag_ok(tag):
    """One tag under SPEC.md 3.7's rule: 1-16 of a-z, 0-9 and '-'."""
    return isinstance(tag, str) and 1 <= len(tag) <= TAG_MAX \
        and all(c in TAG_CHARS for c in tag)


def normalize_tags(value):
    """A manifest `tags` as a host reads it: of the first TAGS_MAX entries,
    the ones that are tags, each once, in order. Not an array is no tags."""
    if not isinstance(value, (list, tuple)):
        return []
    out = []
    for tag in value[:TAGS_MAX]:
        if tag_ok(tag) and tag not in out:
            out.append(tag)
    return out


def parse_flags(text):
    """flags.moyflags (SPEC.md 3.5): two hex digits per tile in tile order,
    whitespace ignored, a short file leaves the rest zero."""
    hexd = "".join(text.split())
    if len(hexd) % 2 or len(hexd) > 1024:
        raise ValueError("expected up to 512 hex byte pairs, got %d digits" % len(hexd))
    out = bytearray(512)
    for i in range(0, len(hexd), 2):
        out[i // 2] = int(hexd[i:i + 2], 16)
    return out


def flags_to_hex(flags):
    """The file form: sixteen lines of thirty-two tiles."""
    lines = []
    for row in range(16):
        lines.append("".join("%02x" % flags[row * 32 + i] for i in range(32)))
    return "\n".join(lines) + "\n"


class Cart:
    """A loaded cart: its manifest, its script source and its assets.

    Holds no console state -- no canvas, no VM, no audio. A host builds those
    and points them at this."""

    def __init__(self, manifest, source, sheet=None, tilemap=None,
                 sounds=None, config=None, name=None, flags=None, sources=None,
                 clips=None):
        self.manifest = manifest
        self.source = source
        # SPEC.md 4: every script the host runs, in order, each its own chunk.
        # `source` stays the AUTHORED one (the file an editor opens and a crash
        # line belongs to); a one-file cart is the same thing said once.
        self.sources = list(sources) if sources else [(self.main, source)]
        self.sheet = sheet if sheet is not None else SpriteSheet()
        self.tilemap = tilemap if tilemap is not None else TileMap()
        # SPEC.md 3.5: one byte per tile, 512 tiles, absent = all zero.
        self.flags = flags if flags is not None else bytearray(512)
        self.sounds = sounds if sounds is not None else {}
        self.config = config if config is not None else {}
        # SPEC.md 8.4: {file: bytes} of the clips the bank names and the cart
        # carries (clip_files); a named file it lacks is absent, and plays silent.
        self.clips = clips if clips is not None else {}
        self.name = name

    # -- the manifest fields a host actually reads --------------------------

    @property
    def title(self):
        return self.manifest.get("title") or self.name or "untitled"

    @property
    def author(self):
        return self.manifest.get("author")

    @property
    def main(self):
        return self.manifest.get("main") or DEFAULT_MAIN

    @property
    def fps(self):
        """30 (default) or 60. A host that cannot sustain 60 for this cart falls
        back to 30 rather than running at an unstable rate in between
        (SPEC.md 5) -- that decision is the host's, made per frame, not here."""
        v = self.manifest.get("fps", DEFAULT_FPS)
        return v if v in VALID_FPS else DEFAULT_FPS

    @property
    def runtime(self):
        return self.manifest.get("runtime") or "lua"

    @property
    def extensions(self):
        v = self.manifest.get("extensions")
        return list(v) if isinstance(v, (list, tuple)) else []

    @property
    def needs(self):
        """What the cart cannot be played without (SPEC.md 7.3), {} for none."""
        return parse_needs(self.manifest)

    @property
    def input_kinds(self):
        """Which input groups the cart reads, or None when undeclared.

        Advisory only (SPEC.md 7.3): a host uses it to decide whether to draw
        soft controls. None means "show everything". It is never a requirement
        -- a cart listing "touch" still plays on a device without one, because
        every cart MUST be playable with buttons alone."""
        v = self.manifest.get("input")
        if not isinstance(v, (list, tuple)):
            return None
        kinds = [k for k in v if k in INPUT_KINDS]
        return kinds or None

    @property
    def palette(self):
        """The cart's colour table: its own 64 if it shipped one, else the
        default (SPEC.md 2.2)."""
        v = self.manifest.get("palette")
        if v is None:
            return _palette.MOY64
        return _palette.parse(v)

    @property
    def canvas_size(self):
        """The declared raster as (w, h): (320, 240) unless the manifest says
        smaller (SPEC.md 3.1). Hand this to Canvas(width, height)."""
        w, h = (self.manifest.get("canvas") or CANVAS_SIZES[0]).split("x")
        return int(w), int(h)

    def icon(self):
        return _normalize_icon(self.manifest.get("icon"), self.sheet.count)

    @property
    def description(self):
        return normalize_description(self.manifest.get("description"))

    @property
    def genre(self):
        return normalize_genre(self.manifest.get("genre"))

    @property
    def tags(self):
        return normalize_tags(self.manifest.get("tags"))

    # -- construction -------------------------------------------------------

    @classmethod
    def from_files(cls, files, name=None, supported_extensions=(),
                   supported_runtimes=("lua",), touches=None):
        """Build from a {filename: bytes-or-str} map.

        `supported_extensions` / `supported_runtimes` are what THIS host
        implements. Both are checked before anything else is parsed, so a cart
        the console cannot run is refused before it costs a sheet decode.
        `touches` is how many contacts the host reads at once (SPEC.md 7.3), 0
        with no pointer; a cart whose `needs` asks more is refused. None does
        not check: an author's tool runs such a cart anyway (needs_unmet says
        why it would be refused).

        Extensions default to none, which is what SPEC.md 10 now defines: no
        standard extension exists, so the only names a host grants here are its
        own `vendor.feature` ones."""
        if MANIFEST not in files:
            raise CartError("no %s -- a cart folder must have one (SPEC.md 3)" % MANIFEST)
        try:
            manifest = json.loads(_text(files[MANIFEST]))
        except ValueError as exc:
            raise CartError("%s is not valid JSON: %s" % (MANIFEST, exc))
        if not isinstance(manifest, dict):
            raise CartError("%s must be a JSON object" % MANIFEST)

        fmt = manifest.get("format")
        level = format_level(fmt)
        if level is None:
            raise CartError('format is %r, not "moy-" and a level (SPEC.md 13)' % (fmt,))
        if level > LEVEL:
            raise Unsupported('this cart needs a newer console: it is "%s", this '
                              'console runs "%s" (SPEC.md 13)' % (fmt, FORMAT))
        if not manifest.get("title"):
            raise CartError("manifest has no title (required, SPEC.md 3.1)")

        runtime = manifest.get("runtime") or "lua"
        if runtime not in supported_runtimes:
            raise Unsupported(
                'this console has no "%s" runtime; it can run: %s'
                % (runtime, ", ".join(supported_runtimes)))

        exts = manifest.get("extensions") or []
        if isinstance(exts, (list, tuple)):
            missing = [e for e in exts if e not in supported_extensions]
            if missing:
                raise Unsupported(
                    "this console does not implement: %s" % ", ".join(str(m) for m in missing))

        # canvas is the other capability field (SPEC.md 1, 3.1): a size outside
        # the closed set is refused, never run at the wrong dimensions.
        cv = manifest.get("canvas")
        if cv is not None and cv not in CANVAS_SIZES:
            raise Unsupported(
                'this console has no %r canvas; a moy-1 cart declares one of: %s'
                % (cv, ", ".join(CANVAS_SIZES)))

        needs = parse_needs(manifest)
        parse_buttons(manifest)
        if touches is not None:
            why = needs_unmet(needs, touches)
            if why:
                raise Unsupported(why + " (SPEC.md 7.3)")

        main = manifest.get("main") or DEFAULT_MAIN
        if main not in files:
            raise CartError("manifest names main %r but the cart has no such file" % main)
        source = _text(files[main])
        # SPEC.md 4: `sources` is the whole load order, `main` one entry in it.
        # Absent, it is [main] -- so every cart written before the field reads
        # exactly as it did. Present and wrong, it is refused rather than
        # part-run: a cart missing its prologue fails inside the author's code,
        # which is the one report that sends the reader the wrong way.
        names = manifest.get(SOURCES)
        if names is None:
            sources = [(main, source)]
        else:
            if (not isinstance(names, (list, tuple)) or not names
                    or not all(isinstance(n, str) for n in names)):
                raise CartError('manifest "sources" must be a non-empty list of '
                                "file names (SPEC.md 4)")
            if len(set(names)) != len(names):
                raise CartError('manifest "sources" names the same file twice; '
                                "each script runs once (SPEC.md 4)")
            if main not in names:
                raise CartError('manifest "sources" does not list main %r; '
                                "SPEC.md 4 requires it" % main)
            for n in names:
                if n not in files:
                    raise CartError('manifest "sources" names %r but the cart '
                                    "has no such file" % n)
            sources = [(n, _text(files[n])) for n in names]

        sheet = SpriteSheet()
        if SPRITES in files:
            try:
                sheet = SpriteSheet.from_hex(_text(files[SPRITES]))
            except SheetError as exc:
                raise CartError("%s: %s" % (SPRITES, exc))

        tilemap = TileMap()
        if MAP in files:
            try:
                tilemap = TileMap.from_hex(_text(files[MAP]))
            except SheetError as exc:
                raise CartError("%s: %s" % (MAP, exc))

        flags = bytearray(512)
        if FLAGS in files:
            try:
                flags = parse_flags(_text(files[FLAGS]))
            except ValueError as exc:
                raise CartError("%s: %s" % (FLAGS, exc))

        sounds = {}
        if SOUNDS in files:
            try:
                sounds = json.loads(_text(files[SOUNDS])) or {}
            except ValueError as exc:
                raise CartError("%s is not valid JSON: %s" % (SOUNDS, exc))

        # config.json is the author's own tuning surface, hand-edited by
        # definition (SPEC.md 9). A syntax error in it must not cost the player
        # the game -- cfg() falls back to its defaults and the cart runs.
        config = {}
        if CONFIG in files:
            try:
                config = json.loads(_text(files[CONFIG])) or {}
            except ValueError:
                config = {}

        # A cart-supplied palette is validated at load so a bad one is a load
        # error rather than a crash on the first cls().
        if manifest.get("palette") is not None:
            try:
                _palette.parse(manifest["palette"])
            except Exception as exc:
                raise CartError("manifest palette: %s" % exc)

        clips = dict((n, bytes(files[n])) for n in clip_files(sounds) if n in files)
        return cls(manifest, source, sheet, tilemap, sounds, config, name=name,
                   flags=flags, sources=sources, clips=clips)


def load_cart(path, **kw):
    """Read a .moy folder (or a packed .moy file) from disk.

    Host convenience only -- moycore itself never touches a filesystem, so a
    browser or a frozen firmware image can use `Cart.from_files` instead."""
    import os

    if not os.path.isdir(path):
        from .pack import read_pack
        files = read_pack(path)
        name = os.path.basename(path)
        if name.endswith(".moy"):
            name = name[:-4]
        return Cart.from_files(files, name=name, **kw)

    files = {}
    for entry in os.listdir(path):
        full = os.path.join(path, entry)
        if os.path.isfile(full):
            f = open(full, "rb")
            try:
                files[entry] = f.read()
            finally:
                f.close()
    name = os.path.basename(os.path.normpath(path))
    if name.endswith(".moy"):
        name = name[:-4]
    return Cart.from_files(files, name=name, **kw)
