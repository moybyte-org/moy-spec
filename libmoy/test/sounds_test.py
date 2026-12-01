#!/usr/bin/env python3
"""An sfx's optional `name` (SPEC.md 8.1), a label that never changes playback,
a chord step (SPEC.md 8.1), and a clip (SPEC.md 8.4), an sfx the cart carries
as a recording.

  * moycore.Cart keeps sounds.json as written, so a tool that loads and writes
    it back carries every name (an empty one too).
  * moycore.sound_name reads a name the way every host does: a non-string is no
    name, one past 24 characters is cut to 24.
  * `moy check` warns on a non-string name and on a long one, on a chord
    interval outside 0-15 and an arpeggio on a chord step, and on nothing a
    valid bank says.
  * SPEC.md states the bound moycore holds.

The C reader's half (the name parses and never reaches the sound) is
audio_test.c. Run by `make sounds-test`.
"""
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)

from moycore import cart as mcart                             # noqa: E402
from moycore import check as mcheck                           # noqa: E402

FAIL = []


def expect(what, got, want):
    if got != want:
        FAIL.append("%s: wanted %r, got %r" % (what, want, got))


def cart(bank):
    man = {"format": "moy-1", "title": "T"}
    return mcart.Cart.from_files({"manifest.json": json.dumps(man).encode("utf-8"),
                                  "main.lua": b"function _draw() cls(0) end\n",
                                  "sounds.json": json.dumps(bank).encode("utf-8")})


def sound_findings(bank):
    return [(level, code) for level, code, _ in mcheck.check_cart(cart(bank))
            if code == "sounds.name"]


def clip_findings(bank, extra):
    files = {"manifest.json": json.dumps({"format": "moy-1", "title": "T"}).encode("utf-8"),
             "main.lua": b"function _draw() cls(0) end\n",
             "sounds.json": json.dumps(bank).encode("utf-8")}
    files.update(extra)
    c = mcart.Cart.from_files(files)
    return c, [(level, code) for level, code, _ in mcheck.check_cart(c, files)
               if code == "sounds.clip"]


def clip_checks(step):
    """SPEC.md 8.4: a clip is kept, read and checked; a host plays it silent
    rather than refusing the cart, so every finding is a warning."""
    pcm = b"\x00\x10" * 100
    bank = {"sfx": [{"clip": "clip_00.pcm", "name": "roar"}, {"steps": step},
                    {"clip": "clip_00.pcm", "loop": True}]}
    c, found = clip_findings(bank, {"clip_00.pcm": pcm})
    expect("a clip entry survives the load", c.sounds, bank)
    expect("the clip's file is the cart's", c.clips, {"clip_00.pcm": pcm})
    expect("a good clip draws nothing", found, [])
    expect("clip names", [mcart.clip_name(e) for e in
                          ({"clip": "a.pcm"}, {"clip": "A.pcm"}, {"clip": "a.wav"},
                           {"clip": ".pcm"}, {"clip": "a/b.pcm"}, {"clip": 3},
                           {"clip": "x" * 20 + ".pcm"}, {"clip": "x" * 21 + ".pcm"},
                           {"steps": step})],
           ["a.pcm", None, None, None, None, None, "x" * 20 + ".pcm", None, None])
    expect("a missing file warns",
           clip_findings(bank, {})[1], [("warn", "sounds.clip")])
    expect("a bad name warns",
           clip_findings({"sfx": [{"clip": "Roar.PCM"}]}, {})[1],
           [("warn", "sounds.clip")])
    expect("past 2 seconds warns",
           clip_findings(bank, {"clip_00.pcm": b"\0\0" * (mcart.CLIP_FRAMES + 1)})[1],
           [("warn", "sounds.clip")])
    nine = {"sfx": [{"clip": "c%d.pcm" % i} for i in range(9)]}
    expect("a ninth file warns",
           clip_findings(nine, dict(("c%d.pcm" % i, pcm) for i in range(9)))[1],
           [("warn", "sounds.clip")])
    expect("eight files are loaded", len(mcart.clip_files(nine)), mcart.CLIP_FILES)


def chord_checks():
    """SPEC.md 8.1's chord step: kept as written, and `moy check` warns on an
    interval a host reads as no voice and on an arpeggio it ignores."""
    def found(steps):
        return [(level, code) for level, code, _ in
                mcheck.check_cart(cart({"sfx": [{"steps": steps}]}))
                if code == "sounds.chord"]
    steps = [[48, 5, 5, 0, 4, 7], [45, 5, 5, 0, 3], [43, 1, 5, 4, 0, 7], [40, 1, 5, 6, 0, 0]]
    expect("a chord bank survives the load", cart({"sfx": [{"steps": steps}]}).sounds,
           {"sfx": [{"steps": steps}]})
    expect("chord steps draw nothing", found(steps), [])
    expect("an interval past 15 warns", found([[48, 5, 5, 0, 16]]), [("warn", "sounds.chord")])
    expect("a negative interval warns", found([[48, 5, 5, 0, 4, -1]]), [("warn", "sounds.chord")])
    expect("an arpeggio on a chord warns", found([[48, 5, 5, 6, 4, 7]]),
           [("warn", "sounds.chord")])
    expect("a sound with no steps draws nothing", found(None), [])


def main():
    step = [[57, 0, 7]]
    bank = {"sfx": [{"name": "coin", "steps": step},
                    {"steps": step},
                    {"name": "", "steps": step},
                    {"name": "naïve ☃", "steps": step}],
            "music": [{"pattern": [0]}]}
    loaded = cart(bank).sounds
    expect("a loaded bank is the written bank", loaded, bank)
    expect("it survives a second trip",
           cart(json.loads(json.dumps(loaded))).sounds, bank)

    expect("name read", [mcart.sound_name(e) for e in bank["sfx"]],
           ["coin", None, "", "naïve ☃"])
    expect("24 characters kept",
           mcart.sound_name({"name": "a" * 24}), "a" * 24)
    expect("25 characters cut", mcart.sound_name({"name": "a" * 25}), "a" * 24)
    expect("not a string", mcart.sound_name({"name": 7}), None)
    expect("not an entry", mcart.sound_name(None), None)

    expect("valid names draw nothing", sound_findings(bank), [])
    expect("long name warns",
           sound_findings({"sfx": [{"name": "a" * 25, "steps": step}]}),
           [("warn", "sounds.name")])
    expect("24 characters draw nothing",
           sound_findings({"sfx": [{"name": "a" * 24, "steps": step}]}), [])
    expect("non-string name warns",
           sound_findings({"sfx": [{"name": 3, "steps": step}]}),
           [("warn", "sounds.name")])
    expect("no bank, no finding", sound_findings({}), [])

    clip_checks(step)
    chord_checks()

    with open(os.path.join(ROOT, "SPEC.md"), encoding="utf-8") as f:
        spec = f.read()
    said = re.search(r"`\"name\"`.*?at\s+most 24 characters", spec, re.S)
    if not said or mcart.SOUND_NAME_MAX != 24:
        FAIL.append("SPEC.md 8.1 does not say %d characters" % mcart.SOUND_NAME_MAX)
    for said in ("at 11,025 Hz", "at most 22,050 frames (2 seconds)", "at most 8",
                 "at most 24 bytes"):
        if said not in re.sub(r"\s+", " ", spec):
            FAIL.append("SPEC.md 8.4 no longer says %r" % said)
    if (mcart.CLIP_RATE, mcart.CLIP_FRAMES, mcart.CLIP_FILES, mcart.CLIP_NAME_MAX) \
            != (11025, 22050, 8, 24):
        FAIL.append("moycore's clip bounds are not SPEC.md 8.4's")

    for line in FAIL:
        print("sounds: " + line)
    if FAIL:
        return 1
    print("sounds: an sfx name, a chord step and a clip are kept, read and checked "
          "as SPEC.md 8.1 and 8.4 say")
    return 0


if __name__ == "__main__":
    sys.exit(main())
