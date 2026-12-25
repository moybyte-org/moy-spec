"""The verb table (SPEC.md 6, 7, 9) and the input model.

`make_api` returns a plain dict of {name: callable}. That is the whole language
seam: a Lua host installs the dict as globals, a C host wraps each entry, the
conformance raster suite calls them directly. moycore does not embed a VM and
does not want to -- SPEC.md 4 says a cart is Lua 5.4, and which Lua that is
(a C VM, a MicroPython usermod, a browser build) is a host's decision.

Everything a cart can reach is in this dict. There is no ambient global, no
import, no way out -- SPEC.md 0's "out of scope, permanently" list is enforced
by there being nothing here to enforce it against.
"""

from . import canvas as _canvas

BUTTONS = ("left", "right", "up", "down", "a", "b", "run",
           "x", "y", "l", "r", "select", "start")
REQUIRED_BUTTONS = ("left", "right", "up", "down", "a", "b")
PMEM_SLOTS = 256
PMEM_MIN = -2147483648
PMEM_MAX = 2147483647
TOUCHES = 5        # touch(0), the pointer, and touch(1)..touch(4) (SPEC.md 7.3)


class Quit(Exception):
    """Raised by quit(). The host catches it and returns to wherever the cart
    was launched from -- it is a normal ending, not an error (SPEC.md 9)."""


class Input:
    """Button, pointer and keyboard state for one tick.

    THE FRAME CONTRACT, and it only reads correctly one way round: the host
    pushes its physical hardware in (`set_held`, `set_pointer`, `push_key`) and
    THEN calls `tick()`, which computes this frame's press edges against last
    frame's state. Only after that are btn/btnp/touch correct.

        inp.set_held(my_buttons())    # 1. push what the hardware says
        inp.tick()                    # 2. compute the edges
        cart_update(dt)               # 3. now the cart may read

    Pushing after `tick()` loses the edge -- btnp would read a transition
    against state that was never snapshotted -- so the order is part of the
    interface, not a style preference.

    The console defines LOGICAL buttons only -- what maps onto `left` is the
    host's business and no two implementations need agree.

    Player 0 is always this console's own controls. Higher slots stay empty
    until a host registers a transport for them, which is what makes a
    two-player cart portable by construction: it asks players() >= 2 at runtime
    and adapts, rather than being refused at load time by every single-pad
    console."""

    def __init__(self, players=1, size=(320, 240)):
        n = max(1, int(players))
        self.size = (int(size[0]), int(size[1]))   # the canvas a contact clamps to
        self._held = [set() for _ in range(n)]
        self._prev = [set() for _ in range(n)]
        self._pressed = [set() for _ in range(n)]     # this frame's 0->1 edges
        self._pointer = None           # (x, y, held) or None
        self._ptr_was_held = False     # last frame's held, for the tap edge
        self._ptr_tapped = False
        self._ptr_id = None            # the contact the pointer follows, while it is down
        self._ptr_tap = None           # (x, y): a contact that pressed and lifted as the pointer
        self._down = []                # the host's contacts down now: (id, x, y), press order
        self._taps = []                # pressed and lifted since the last tick: (id, x, y)
        self._slot = [None] * TOUCHES  # touch(1)..touch(4): [id, x, y, tapped, held]
        self._refused = set()          # contacts that found no slot, until they lift
        self._keys = set()
        self._prev_keys = set()
        self._key_pressed = set()
        self._last_key = 0
        self._textmode = False

    # -- host side ----------------------------------------------------------

    def set_held(self, names, player=0):
        """Replace player `player`'s held set. Names outside BUTTONS are
        dropped: a host with extra hardware buttons keeps them to itself, and a
        cart polling for one reads not-pressed exactly as it would on a console
        that hasn't got it."""
        if 0 <= player < len(self._held):
            self._held[player] = set(n for n in names if n in BUTTONS)

    def set_pointer(self, x, y, held):
        self._pointer = (int(x), int(y), bool(held))

    def clear_pointer(self):
        self._pointer = None

    def set_contacts(self, down, taps=()):
        """The host's touch contacts for the next tick. `down` is (id, x, y)
        for each contact down now, in the order they pressed; `taps` is
        (id, x, y) for each that pressed and lifted since the last tick, at its
        lift place. An id is the host's, any value that lasts from a contact's
        press to its lift.

        THE SLOTS (SPEC.md 7.3). The pointer binds to a contact that presses
        while the pointer is free and follows it to its lift: that contact is
        touch(0), and on its lift the pointer stays where it lifted, not
        held. Every other contact takes the lowest free slot of 1..4 and keeps
        it to its lift; one that finds none is not the cart's until it lifts.
        A contact in a slot is nil from the tick after its lift, and its place
        is clamped to the canvas. A tap (`taps`) is there for one tick, tapped
        and not held, so a quick tap is never lost to a slow tick."""
        self._down = [(c[0], int(c[1]), int(c[2])) for c in down]
        self._taps = [(c[0], int(c[1]), int(c[2])) for c in taps]

    def push_key(self, code):
        self._keys.add(int(code))
        self._last_key = int(code)

    def release_key(self, code):
        self._keys.discard(int(code))

    def tick(self):
        """Latch this frame's press edges. Call AFTER pushing input, BEFORE the
        cart reads (see the class docstring).

        Every edge is computed once here and then only read, which is what makes
        btnp fire exactly once per physical press with no autorepeat
        (SPEC.md 12.2) no matter how many times the cart calls it in a frame."""
        for p in range(len(self._held)):
            self._pressed[p] = self._held[p] - self._prev[p]
            self._prev[p] = set(self._held[p])
        self._key_pressed = self._keys - self._prev_keys
        self._prev_keys = set(self._keys)
        self._tick_contacts()
        held = self._pointer is not None and self._pointer[2]
        self._ptr_tapped = held and not self._ptr_was_held
        if self._ptr_tap is not None:
            self._pointer = (self._ptr_tap[0], self._ptr_tap[1], False)
            self._ptr_tapped = True
            self._ptr_tap = None
        self._ptr_was_held = held

    def _tick_contacts(self):
        """The contacts set_contacts gave, into the pointer and the slots."""
        down = {c[0]: c for c in self._down}
        w, h = self.size
        if self._ptr_id is not None:
            c = down.get(self._ptr_id)
            if c is not None:
                self._pointer = (c[1], c[2], True)
            else:
                p = self._pointer
                if p is not None:
                    self._pointer = (p[0], p[1], False)
                self._ptr_id = None
        slots = self._slot
        for k in range(1, TOUCHES):
            s = slots[k]
            if s is None:
                continue
            c = down.get(s[0])
            if c is None:
                slots[k] = None
            else:
                slots[k] = [s[0], min(max(c[1], 0), w - 1), min(max(c[2], 0), h - 1), False, True]
        self._refused &= set(down)
        held = [s[0] for s in slots if s is not None]
        for c in self._down:
            cid = c[0]
            if cid == self._ptr_id or cid in held or cid in self._refused:
                continue
            self._take(cid, c[1], c[2], True)
        for cid, x, y in self._taps:
            if cid not in down and cid != self._ptr_id and cid not in held:
                self._take(cid, x, y, False)
        self._taps = []

    def _take(self, cid, x, y, held):
        """A new contact: the pointer when it is free, else the lowest free slot."""
        p = self._pointer
        if self._ptr_id is None and self._ptr_tap is None and not (p is not None and p[2]):
            if held:
                self._ptr_id = cid
                self._pointer = (x, y, True)
            else:
                self._ptr_tap = (x, y)
            return
        w, h = self.size
        for k in range(1, TOUCHES):
            if self._slot[k] is None:
                self._slot[k] = [cid, min(max(x, 0), w - 1), min(max(y, 0), h - 1), True, held]
                return
        if held:
            self._refused.add(cid)

    def end_frame(self):
        self._last_key = 0

    # -- cart side ----------------------------------------------------------

    def players(self):
        return len(self._held)

    def btn(self, name, player=None):
        return self._on(self._held, name, player)

    def btnp(self, name, player=None):
        return self._on(self._pressed, name, player)

    @staticmethod
    def _on(pads, name, player):
        """`name` on `player`'s controller, or with none on any (SPEC.md 7.3)."""
        if player is None:
            return any(name in p for p in pads)
        return 0 <= int(player) < len(pads) and name in pads[int(player)]

    def touch(self, i=0):
        """touch(0), touch(): the pointer's (x, y, tapped, held), or None when
        the host has no pointer. touch(1)..touch(4): the contact in that slot,
        or None (SPEC.md 7.3, set_contacts).

        `tapped` is the press edge so a cart scores at most one hit per tap;
        `held` stays true through a drag, so the same cart can also track one."""
        i = int(i or 0)
        if i != 0:
            s = self._slot[i] if 0 < i < TOUCHES else None
            return None if s is None else (s[1], s[2], s[3], s[4])
        if self._pointer is None:
            return None
        x, y, held = self._pointer
        return (x, y, self._ptr_tapped, held)

    def key(self, code=None):
        if code is None:
            return self._last_key
        return int(code) in self._keys

    def keyp(self, code=None):
        if code is None:
            return self._last_key
        return int(code) in self._key_pressed

    def textmode(self, on=None):
        if on is None:
            return self._textmode
        self._textmode = bool(on)
        return self._textmode


class _Rng:
    """A small deterministic PRNG (xorshift32) behind rnd().

    NOTE FOR THE SPEC: SPEC.md 9 defines rnd()'s RANGE but not its SEQUENCE, so
    two conforming hosts can disagree on every random number and both be right.
    That is fine for gameplay and fatal for golden frames -- a conformance scene
    cannot call rnd() today. Either the spec pins a generator or the suite
    forbids rnd(); this implementation picks a defined one so the question is at
    least askable. Flagged, not decided."""

    def __init__(self, seed=1):
        self.seed(seed)

    def seed(self, s):
        s = int(s) & 0xFFFFFFFF
        self._s = s if s else 0x9E3779B9

    def next_u32(self):
        s = self._s
        s ^= (s << 13) & 0xFFFFFFFF
        s ^= s >> 17
        s ^= (s << 5) & 0xFFFFFFFF
        self._s = s & 0xFFFFFFFF
        return self._s

    def random(self):
        return self.next_u32() / 4294967296.0


class Pmem:
    """256 persistent slots, each one signed 32-bit integer (SPEC.md 9).

    Exactly what SPEC.md 4.2 makes a Lua integer, which is where every stored
    value comes from and returns to -- a wider slot would accept numbers the
    cart could not read back. `flush` is the host's to implement; writes MAY be
    deferred but MUST land before the cart exits."""

    def __init__(self, values=None, on_write=None):
        self.values = [0] * PMEM_SLOTS
        if values:
            for i in range(min(PMEM_SLOTS, len(values))):
                self.values[i] = int(values[i])
        self.dirty = False
        self._on_write = on_write

    def get(self, i):
        i = int(i)
        if 0 <= i < PMEM_SLOTS:
            return self.values[i]
        return 0

    def set(self, i, v):
        i = int(i)
        if not (0 <= i < PMEM_SLOTS):
            return
        v = int(v)
        if v < PMEM_MIN or v > PMEM_MAX:
            v = ((v - PMEM_MIN) % (PMEM_MAX - PMEM_MIN + 1)) + PMEM_MIN
        self.values[i] = v
        self.dirty = True
        if self._on_write is not None:
            self._on_write(i, v)


# SPEC.md 9.1, 16.12: the longest name `read` and `list_files` take, the longest
# writable path, and the most one `write` keeps.
FILE_NAME_MAX = 255
FILE_PATH_MAX = 64
FILE_WRITE_MAX = 1048576


def _inside(name):
    """SPEC.md 16.6's rule: '/'-separated, every segment non-empty and
    neither "." nor "..", no backslash and no NUL."""
    return bool(name) and "\\" not in name and "\0" not in name \
        and all(seg not in ("", ".", "..") for seg in name.split("/"))


class Files:
    """A cart's files (SPEC.md 9.1): the ones it shipped, `shipped` as
    {path: bytes}, and the ones it wrote, kept in `store`, a dict a host
    persists as it likes -- None keeps nothing, and every write answers -3.
    `writable` is the manifest's entries. Names and data are bytes, as a Lua
    string is; a str is taken as its UTF-8."""

    def __init__(self, shipped=None, writable=(), store=None):
        self.shipped = dict(shipped or {})
        self.store = store
        self.entries = [e for e in (writable or ()) if isinstance(e, str)
                        and len(e.encode("utf-8")) <= FILE_PATH_MAX
                        and _inside(e[:-1] if e.endswith("/") else e)]

    @staticmethod
    def _name(s):
        return s.decode("utf-8", "surrogateescape") if isinstance(s, bytes) else str(s)

    def writable(self, path):
        if len(path.encode("utf-8", "surrogateescape")) > FILE_PATH_MAX or not _inside(path):
            return False
        return any(path == e or (e.endswith("/") and path.startswith(e) and path != e)
                   for e in self.entries)

    def read(self, name, offset=0, n=None):
        name = self._name(name)
        if len(name.encode("utf-8", "surrogateescape")) > FILE_NAME_MAX \
                or not _inside(name) or offset < 0 or n == 0:
            return b""
        if self.store is not None and self.writable(name) and name in self.store:
            data = self.store[name]
        else:
            data = self.shipped.get(name, b"")
        data = data[offset:]
        return data if n is None or n < 0 else data[:n]

    def write(self, path, data):
        path = self._name(path)
        if not self.writable(path):
            return -1
        data = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        if len(data) > FILE_WRITE_MAX:
            return -2
        if self.store is None:
            return -3
        self.store[path] = data
        return 0

    def erase(self, path):
        path = self._name(path)
        if self.store is None or not self.writable(path) or path not in self.store:
            return -1
        del self.store[path]
        return 0

    def list_files(self, prefix=""):
        prefix = self._name(prefix)
        paths = set(self.shipped) | set(self.store or ())
        return sorted((p for p in paths if p.startswith(prefix)),
                      key=lambda p: p.encode("utf-8", "surrogateescape"))


class Menu:
    """menuitem's rows (SPEC.md 9). A host with a pause menu shows `rows()` as
    it opens and calls `choose(index)` at the top of the tick after the player
    chose one, before the cart's _update; one without uses neither."""

    ROWS = 5

    def __init__(self):
        self._rows = {}

    def item(self, index, label=None, fn=None):
        if index not in range(1, self.ROWS + 1):
            return
        label = str(label) if isinstance(label, (str, int, float)) else ""
        if label and fn is not None:
            self._rows[int(index)] = (label, fn)
        else:
            self._rows.pop(int(index), None)

    def rows(self):
        return [(i, self._rows[i][0]) for i in sorted(self._rows)]

    def choose(self, index):
        row = self._rows.get(index)
        if row is not None:
            row[1]()


class Display:
    """What `background` and `view` declare -- presentation state a host reads
    back (SPEC.md 6).

    Both are CORE verbs whose effect depends on the host, the way `touch` reads
    nil where there is no pointer. `bg` is the backdrop to repaint before each
    `_draw`, `None` until a cart declares one; `view_w`/`view_h` are the region
    the cart says it uses, the full canvas until it narrows them. A host that
    can do better than a flat clear, or can composite that region at an integer
    scale, takes the callbacks; a host that does neither still leaves both calls
    working -- which is why neither verb is an extension and neither needs a
    `~= nil` guard.
    """

    def __init__(self, w, h, on_background=None, on_view=None):
        self.bg = None
        self.view_w = int(w)
        self.view_h = int(h)
        self._on_background = on_background
        self._on_view = on_view

    def begin_frame(self, canvas):
        """The flat-clear fallback: what a host does before `_draw` when it has
        nothing better. `background(c)` is `cls(c)` said once, so a host with no
        cached backdrop to restore honours it by clearing here."""
        if self.bg is not None:
            canvas.cls(self.bg)


def make_api(canvas, cart=None, input=None, audio=None, pmem=None,
             clock=None, rng=None, display=None, extensions=(), files=None,
             menu=None):
    """The cart's entire global namespace.

    `canvas` is where drawing lands, `cart` supplies the sheet/tilemap/config,
    `input` the buttons, `audio` the sound backend (None is legal -- SPEC.md 8.3
    says silence is a valid rendering and a cart MUST NOT depend on audio).
    `clock` returns milliseconds since the cart started, `display` collects
    what `background` and `view` declare, `files` holds the cart's files
    (SPEC.md 9.1; None reads nothing and keeps nothing), `menu` its rows on the
    host's pause menu (a Menu; None shows none).

    `extensions` names the extensions this host grants. SPEC.md 10 defines no
    STANDARD ones -- the two that lived there are core now -- so this is for a
    console's own `vendor.feature` verbs, and every name in the dict below is
    core, present on every conforming host.
    """
    sheet = cart.sheet if cart is not None else None
    tilemap = cart.tilemap if cart is not None else None
    config = cart.config if cart is not None else {}
    inp = input if input is not None else Input()
    inp.size = (canvas.w, canvas.h)           # where touch(1)..touch(4) clamp
    mem = pmem if pmem is not None else Pmem()
    fs = files if files is not None else Files()
    r = rng if rng is not None else _Rng()
    disp = display if display is not None else Display(canvas.w, canvas.h)

    if clock is None:
        import time as _time
        _t0 = _time.time()

        def clock():
            return int((_time.time() - _t0) * 1000)

    # -- drawing (SPEC.md 6) ------------------------------------------------

    def spr(n, x, y, colorkey=-1, scale=1, flip=0):
        # SPEC.md 7.1: n is a sheet tile 0-511. A sprite larger than one tile is
        # drawn as its tiles -- adjacent spr calls -- so there is no w/h here.
        if sheet is None:
            return
        canvas.spr_tile(sheet, n, x, y, colorkey, scale, flip)

    def sspr(sx, sy, sw, sh, dx, dy, dw=None, dh=None, colorkey=-1, flip=0):
        if sheet is None:
            return
        canvas.sspr(sheet, sx, sy, sw, sh, dx, dy, dw, dh, colorkey, flip)

    def tline(x0, y0, x1, y1, u, v, du, dv, colorkey=-1):
        if sheet is None or tilemap is None:
            return
        canvas.tline(tilemap, sheet, x0, y0, x1, y1, u, v, du, dv, colorkey)

    flags = cart.flags if cart is not None else bytearray(512)

    def map_(mx=0, my=0, w=None, h=None, sx=0, sy=0, colorkey=-1, scale=1,
             layers=0):
        if sheet is None or tilemap is None:
            return
        canvas.map(tilemap, sheet, mx, my, w, h, sx, sy, colorkey, scale,
                   layers, flags)

    def fget(n, b=None):
        # SPEC.md 7.1: the tile's flag byte, or one bit of it as a boolean.
        n = int(n)
        v = flags[n] if 0 <= n < 512 else 0
        if b is None:
            return v
        return bool((v >> (int(b) & 7)) & 1)

    def fset(n, b, on=None):
        n = int(n)
        if not (0 <= n < 512):
            return
        if on is None:                  # fset(n, byte)
            flags[n] = int(b) & 0xFF
            return
        bit = 1 << (int(b) & 7)
        flags[n] = (flags[n] | bit) if on else (flags[n] & ~bit & 0xFF)

    def mget(x, y):
        return tilemap.mget(x, y) if tilemap is not None else -1

    def sget(x, y):
        # SPEC.md 7.1: the sheet pixel's index, 0 off the sheet or without one.
        return sheet.pget(int(x), int(y)) if sheet is not None else 0

    def sset(x, y, c):
        # A write is what spr() draws next; SpriteSheet.pset bumps its gen so
        # a host's tile cache sees it.
        if sheet is not None:
            sheet.pset(int(x), int(y), c)

    def mset(x, y, tile):
        if tilemap is not None:
            tilemap.mset(x, y, tile)

    def background(c=0):
        # SPEC.md 6: a backdrop repainted before every _draw -- `cls` said once.
        # Recorded whatever the host does with it; Display.begin_frame is the
        # flat clear a host falls back to.
        disp.bg = int(c)
        if disp._on_background is not None:
            disp._on_background(disp.bg)

    def view(w=None, h=None):
        # SPEC.md 6: the cart uses a centered w x h region. A host with a bigger
        # screen composites it at the largest integer scale that fits; one that
        # presents pixel-for-pixel draws it unscaled, which is what it would
        # have done anyway. No args restores the full canvas.
        disp.view_w = canvas.w if w is None else max(0, int(w))
        disp.view_h = canvas.h if h is None else max(0, int(h))
        if disp._on_view is not None:
            disp._on_view(disp.view_w, disp.view_h)

    def make_layer(w, h):
        # SPEC.md 1.1's floor reserves one full-screen layer, so the first call
        # succeeds on every conforming host. A host may still refuse the SECOND,
        # which surfaces as None -- an ordinary allocation failure a cart tests
        # for, not a verb that is missing.
        return canvas.new_layer(w, h)

    def draw_layer(layer, cx=0, cy=0):
        canvas.blit_window_from(layer, cx, cy)

    # -- audio (SPEC.md 8) --------------------------------------------------
    # Every one of these is a no-op without a backend. SPEC.md 8.3: a host that
    # cannot synthesize MUST NOT error, and silence is a valid rendering.

    def sfx(n, chan=None, offset=0, length=0):
        if audio is not None:
            audio.sfx(n, chan, offset, length)

    def music(track, loop=True):
        if audio is not None:
            audio.music(track, loop)

    def beep(freq, dur=0.15):
        if audio is not None:
            audio.beep(freq, dur)

    def music_stop():
        if audio is not None:
            audio.music_stop()

    def sound_stop(chan=None):
        if audio is not None:
            audio.sound_stop(chan)

    def volume(level):
        if audio is not None:
            audio.volume(level)

    # -- state and utility (SPEC.md 9) --------------------------------------

    def cfg(key, default=None):
        return config.get(key, default)

    def pmem_(i, v=None):
        if v is None:
            return mem.get(i)
        mem.set(i, v)
        return None

    def rnd(n=1.0):
        return r.random() * n

    def srand(seed=0):
        # SPEC.md 9: the same seed on this host replays the same sequence. The
        # sequence is _Rng's and nobody else's; see its note.
        r.seed(seed)

    def flr(x):
        return int(x // 1)

    def quit_():
        raise Quit()

    api = {
        # drawing
        "cls": canvas.cls,
        "pix": canvas.pix,
        "line": canvas.line,
        "rect": canvas.rect,
        "rectb": canvas.rectb,
        "circ": canvas.circ,
        "circb": canvas.circb,
        "print": canvas.print,
        "camera": canvas.camera,
        "clip": canvas.clip,
        "pal": canvas.pal,
        "palt": canvas.palt,
        "fillp": canvas.fillp,
        "oval": canvas.oval,
        "ovalb": canvas.ovalb,
        # sprites and map
        "spr": spr,
        "map": map_,
        "mget": mget,
        "mset": mset,
        "sget": sget,
        "sset": sset,
        "fget": fget,
        "fset": fset,
        # input
        "btn": inp.btn,
        "btnp": inp.btnp,
        "players": inp.players,
        "touch": inp.touch,
        "key": inp.key,
        "keyp": inp.keyp,
        "textmode": inp.textmode,
        # audio
        "sfx": sfx,
        "music": music,
        "beep": beep,
        "music_stop": music_stop,
        "sound_stop": sound_stop,
        "volume": volume,
        # state and utility
        "time": clock,
        "pmem": pmem_,
        "cfg": cfg,
        # the cart's files (SPEC.md 9.1)
        "read": fs.read,
        "write": fs.write,
        "erase": fs.erase,
        "list_files": fs.list_files,
        "rnd": rnd,
        "srand": srand,
        "flr": flr,
        "quit": quit_,
        "menuitem": (menu if menu is not None else Menu()).item,
        "W": canvas.w,
        "H": canvas.h,
        # SPEC.md 6: the host-dependent core verbs. Neither can mislead a
        # cart -- an ignored view() presents the region unscaled, an unhonoured
        # background() is a cls -- so both are installed unconditionally.
        "background": background,
        "view": view,
        "make_layer": make_layer,
        "draw_layer": draw_layer,
        # PROVISIONAL (SPEC.md 6.1) -- present so the suite can exercise them,
        # and excluded from conformance until 6.1 leaves TBD.
        "tri": canvas.tri,
        "trib": canvas.trib,
        "sspr": sspr,
        "tline": tline,
    }

    return api


def api_names(extensions=()):
    """The names a conforming host injects -- what SPEC.md 4.1's sandbox ceiling
    is measured against."""
    c = _canvas.Canvas()
    return sorted(make_api(c, extensions=extensions).keys())
