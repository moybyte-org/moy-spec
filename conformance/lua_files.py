#!/usr/bin/env python3
"""A Lua cart's files (SPEC.md 9.1), on every host: one cart, two runs, one store.

    python3 conformance/lua_files.py                   # every host found here
    python3 conformance/lua_files.py --hosts harness,desktop,browser
    python3 conformance/lua_files.py --player "CMD"    # one player

The scene is conformance/lua/files.moy, a Lua cart whose every check is an
assert: it reads the files it shipped, has its bad writes refused (-1), its
write over 1 MiB refused before storage (-2), writes, reads back, erases and
lists, and keeps a mark. Run again on the store the first run left, as after
a restart, it finds what was written and erases it, and the shipped files
answer again.

THE PLAYER PROTOCOL is SPEC.md 11's, with {files}: your player is a command
with {cart}, {out} and {files} in it. It runs the cart's ticks and writes the
last frame to {out}, palette indices, one byte a pixel; it keeps the cart's
written files in the folder {files} names, which is empty for the first run
and holds what the first run left for the second. It exits 0 when the cart
ran, and non-zero when the cart stopped on an error -- a failed check. A run
passes when it exits 0 and its frame is the scene's colour, 11, every pixel.

The hosts this repository has, each found when it is built:

    harness   libmoy/build/run_cart --files       (make -C libmoy lua)
    desktop   libmoy/build/moy-play --dump --files (make -C libmoy play)
    browser   node libmoy/port/wasm/conform.mjs --files  (runner/, and node)

--hosts names the ones that must be present; without it a missing host is
reported and skipped. Exit status is 0 only if every host ran clean.
"""

import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CART = os.path.join(HERE, "lua", "files.moy")
COLOUR = 11


def hosts_here():
    """name -> command template, for every host built in this tree."""
    found = {}
    harness = os.path.join(ROOT, "libmoy", "build", "run_cart")
    if os.path.isfile(harness):
        found["harness"] = '"%s" {cart} {out} --files {files}' % harness
    for exe in ("moy-play", "moy-play.exe"):
        desk = os.path.join(ROOT, "libmoy", "build", exe)
        if os.path.isfile(desk):
            found["desktop"] = '"%s" {cart} --dump {out} --files {files}' % desk
            break
    if shutil.which("node") and os.path.isfile(os.path.join(ROOT, "runner", "moy.mjs")):
        found["browser"] = 'node "%s" {cart} {out} --files {files}' % os.path.join(
            ROOT, "libmoy", "port", "wasm", "conform.mjs")
    return found


def play(command, cart, files):
    """(exit status, the frame written or None, stderr)."""
    fd, out = tempfile.mkstemp(suffix=".bin")
    os.close(fd)
    os.remove(out)
    try:
        cmd = (command.replace("{cart}", '"%s"' % cart).replace("{out}", '"%s"' % out)
               .replace("{files}", '"%s"' % files))
        p = subprocess.run(cmd, shell=True, capture_output=True, timeout=300)
        frame = None
        if os.path.exists(out) and os.path.getsize(out):
            with open(out, "rb") as f:
                frame = f.read()
        return p.returncode, frame, p.stderr.decode("utf-8", "replace").strip()
    finally:
        if os.path.exists(out):
            os.remove(out)


def run_host(label, command, scratch):
    print("%s: %s" % (label, command))
    if "{files}" not in command:
        print("  FAIL  the player keeps no written files: its command has no {files}")
        return 1
    bad = 0
    files = tempfile.mkdtemp(prefix="files-", dir=scratch)
    for run in ("first", "second"):
        rc, frame, err = play(command, CART, files)
        if rc != 0:
            print("  FAIL  %-6s run exited %d: %s" % (run, rc, err[-300:]))
            return bad + 1
        if not frame or any(b != COLOUR for b in frame):
            print("  FAIL  %-6s run: the frame is not the scene's colour %d"
                  % (run, COLOUR))
            return bad + 1
        print("  ok    %-6s run" % run)
    return bad


def main(argv):
    if "--player" in argv:
        hosts = {"player": argv[argv.index("--player") + 1]}
    else:
        hosts = hosts_here()
        if "--hosts" in argv:
            for want in argv[argv.index("--hosts") + 1].split(","):
                if want not in hosts:
                    print("Lua files: the %s host is not built here" % want)
                    return 1
    scratch = tempfile.mkdtemp(prefix="moy-lua-files-")
    bad = 0
    try:
        for label in ("harness", "desktop", "browser", "player"):
            if label in hosts:
                bad += run_host(label, hosts[label], scratch)
        for h in ("harness", "desktop", "browser"):
            if h not in hosts and "player" not in hosts:
                print("%s: not built here, skipped" % h)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    if bad:
        print("\n%d failure%s." % (bad, "" if bad == 1 else "s"))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
