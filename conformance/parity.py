"""Prove moycore renders what the reference console renders -- byte for byte.

moycore was EXTRACTED from the reference implementation (moybyte), so the claim
that it draws the same pixels is a claim about a refactor, and a refactor is
exactly the kind of thing that can be checked mechanically instead of asserted.
This replays every conformance scene through both rasterizers and compares the
framebuffers.

It is also the honest answer to a fair objection: a second implementation of
the same raster is a liability if it drifts. This is the thing that makes drift
loud.

Run it with the reference checkout available, named by --ref or by the
MOYBYTE environment variable:

    python3 conformance/parity.py --ref /path/to/moybyte
    MOYBYTE=/path/to/moybyte python3 conformance/parity.py

It is a developer check: no test or preflight step runs it, and without a
reference checkout named it stops with exit 2 and says how to name one.

WHAT THIS IS NOT: conformance. SPEC.md 11 makes the WebAssembly player the
tiebreaker for golden frames, and this compares two Python rasterizers to each
other. It proves the extraction faithful. Binding the goldens to the wasm player
is a separate job that needs a browser harness.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import moycore                                    # noqa: E402
from conformance import scenes                    # noqa: E402

def is_ref(path):
    """True when path is a moybyte checkout: it holds runtime/canvas.py."""
    return os.path.isfile(os.path.join(path, "runtime", "canvas.py"))


def build_ref(ref_path):
    """Import the reference console's canvas + assets."""
    sys.path.insert(0, ref_path)
    from runtime import canvas as ref_canvas
    from runtime import editors_sheet as ref_sheet
    return ref_canvas, ref_sheet


def _describe_diff(a, b, w=320):
    """Where the two buffers first disagree, and how badly."""
    n = min(len(a), len(b))
    first = None
    count = 0
    for i in range(n):
        if a[i] != b[i]:
            count += 1
            if first is None:
                first = i
    if first is None:
        return None
    return {
        "count": count,
        "total": n,
        "x": first % w,
        "y": first // w,
        "ref": a[first],
        "core": b[first],
    }


def run(ref_path, verbose=False):
    ref_canvas, ref_sheet_mod = build_ref(ref_path)

    failures = []
    skipped = []
    for name, fn in scenes.SCENES:
        # The reference sheet is built at the SPEC's dimensions (16x32 tiles,
        # SPEC.md 3.2) rather than its own 16x16 default, so tile ids past 255
        # exist on both sides and the comparison is about rasterization rather
        # than about sheet size.
        rs = ref_sheet_mod.SpriteSheet(16, 32)
        rt = ref_sheet_mod.TileMap(20, 15)
        scenes._fill_sheet(rs)
        scenes._fill_map(rt)
        rc = ref_canvas.Canvas(320, 240)
        try:
            fn(rc, rs, rt)
        except AttributeError as exc:
            if name in scenes.EXCLUDED:
                # A provisional verb (SPEC.md 6.1) this reference has not
                # grown yet -- tline is spec'd, golden-checked in moycore and
                # libmoy, and "not yet on a device". Not a parity failure:
                # 6.1 promotes verbs on evidence, and which references carry
                # them IS the evidence, so say it rather than crash on it.
                print("  --    %s  (reference lacks it: %s)" % (name, exc))
                skipped.append(name)
                continue
            raise
        flush = getattr(rc, "flush_batch", None)
        if flush is not None:
            flush()          # the reference auto-batches sprites; moycore does not

        cs = moycore.SpriteSheet()
        ct = moycore.TileMap(20, 15)
        scenes._fill_sheet(cs)
        scenes._fill_map(ct)
        cc = moycore.Canvas()
        fn(cc, cs, ct)

        diff = _describe_diff(rc.buf, cc.buf)
        if diff is None:
            if verbose:
                print("  ok    %s" % name)
        else:
            failures.append((name, diff))
            print("  FAIL  %s: %d/%d pixels differ; first at (%d, %d) "
                  "reference=%d moycore=%d"
                  % (name, diff["count"], diff["total"], diff["x"], diff["y"],
                     diff["ref"], diff["core"]))
    return failures, skipped


def main(argv):
    explicit = None
    verbose = "-v" in argv or "--verbose" in argv
    if "--ref" in argv:
        i = argv.index("--ref") + 1
        explicit = argv[i] if i < len(argv) else ""
    ref = explicit if explicit is not None else os.environ.get("MOYBYTE")
    if not ref:
        print("parity: no reference implementation named.", file=sys.stderr)
        print("        pass --ref /path/to/moybyte, or set MOYBYTE to that path.",
              file=sys.stderr)
        return 2
    if not is_ref(ref):
        print("parity: %s is not a moybyte checkout (no runtime/canvas.py)." % ref,
              file=sys.stderr)
        return 2
    print("parity: moycore vs %s" % ref)
    failures, skipped = run(ref, verbose)
    compared = len(scenes.SCENES) - len(skipped)
    tail = " (%d provisional skipped)" % len(skipped) if skipped else ""
    if failures:
        print("\n%d of %d scenes differ." % (len(failures), compared))
        return 1
    print("all %d scenes byte-identical%s." % (compared, tail))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
