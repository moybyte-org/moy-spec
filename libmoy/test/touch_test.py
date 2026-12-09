#!/usr/bin/env python3
"""touch(i)'s slots (SPEC.md 7.3), on the cases in conformance/touch.json.

  * moycore.Input reaches each case's answers: before each tick the case's
    contacts go in (set_contacts), and touch(0) .. touch(4) after the tick
    are the case's, nil as null.
  * the api's touch() is touch(0), and an index outside 0..4 is nil.
  * no case's answers are all nil, which every host would pass.
  * the browser player's module, under node, reaches the same answers from
    the page's contacts, and refuses a cart that needs more touches at once
    than the page reads (libmoy/port/wasm/touch.mjs).

Run by `make touch-test`; the Lua binding's half is `make touch-lua`.
"""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)

from moycore.api import Input, TOUCHES, make_api              # noqa: E402
from moycore.canvas import Canvas                             # noqa: E402

CASES = os.path.join(ROOT, "conformance", "touch.json")
WEB_TOUCH = os.path.join(ROOT, "libmoy", "port", "wasm", "touch.mjs")
WEB_MODULE = os.path.join(ROOT, "runner", "moy.mjs")


def answers(inp):
    return [None if t is None else [t[0], t[1], bool(t[2]), bool(t[3])]
            for t in (inp.touch(i) for i in range(TOUCHES))]


def main():
    cases = json.load(open(CASES, encoding="utf-8"))["cases"]
    bad = 0
    for case in cases:
        inp = Input(size=tuple(case.get("canvas", (320, 240))))
        for n, tick in enumerate(case["ticks"]):
            inp.set_contacts(tick["down"], tick["taps"])
            inp.tick()
            got = answers(inp)
            if got != tick["touch"]:
                print("FAIL %s, tick %d: got %s, want %s" % (case["name"], n, got, tick["touch"]))
                bad += 1
                break
        if not any(any(t) for t in (tk["touch"] for tk in case["ticks"])):
            print("FAIL %s: every answer is nil" % case["name"])
            bad += 1

    cv = Canvas()
    inp = Input()
    api = make_api(cv, None, inp)
    inp.set_contacts([(1, 7, 8), (2, 9, 10)])
    inp.tick()
    if api["touch"]() != api["touch"](0) or api["touch"]() != (7, 8, True, True):
        print("FAIL the api's touch() is not touch(0)")
        bad += 1
    if api["touch"](1) != (9, 10, True, True):
        print("FAIL the api's touch(1)")
        bad += 1
    for i in (-1, TOUCHES, 99):
        if api["touch"](i) is not None:
            print("FAIL touch(%d) is not nil" % i)
            bad += 1

    node = shutil.which("node")
    if not node or not os.path.isfile(WEB_MODULE):
        print("  skip no node or no runner/: the browser player's slots are not run")
    elif subprocess.run([node, WEB_TOUCH, "--module", WEB_MODULE]).returncode != 0:
        print("FAIL the browser player's slots or needs")
        bad += 1

    print("touch-test: %d cases%s" % (len(cases), ", %d failed" % bad if bad else ", every answer"))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
