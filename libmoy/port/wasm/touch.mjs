/* touch(i)'s slots and a cart's `needs` (SPEC.md 7.3), through the browser
 * player's own WebAssembly module.
 *
 *   node touch.mjs [--module runner/moy.mjs]
 *
 * Each case of conformance/touch.json is played the way the page plays it:
 * before each tick, every contact the case has down is handed to
 * moy_web_contact as a pointer pressed (or moved) at its place, every one it
 * no longer has is lifted, and every tap is pressed and lifted at its place
 * between the two ticks. A Lua cart reads touch(0) .. touch(4) and writes the
 * answers to pmem, which the module exposes as memory, so the answers come
 * through the Lua binding the page's carts call. A browser always has a
 * pointer, so touch(0) is never nil here: a case's nil touch(0) is read as
 * the place the pointer was given, not held.
 *
 * Then `needs`: a cart that needs two touches at once is refused at boot by a
 * page that reads one -- the default, and a mouse's -- naming what it needs,
 * and boots on a page that reads two.
 *
 * Exits 0 when every answer is the case's; prints each one that is not.
 */

import { readFileSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = join(HERE, "..", "..", "..");
const args = process.argv.slice(2);
const modPath = args[0] === "--module" ? args[1] : join(ROOT, "runner", "moy.mjs");
const { default: createMoy } = await import("file://" + modPath);
const cases = JSON.parse(readFileSync(join(ROOT, "conformance", "touch.json"), "utf8")).cases;

const MAIN = `
function _update()
  for i = 0, 5 do
    local x, y, tapped, held = touch(i)
    if x == nil then
      pmem(i * 4, -1)
    else
      pmem(i * 4, x) pmem(i * 4 + 1, y)
      pmem(i * 4 + 2, tapped and 1 or 0) pmem(i * 4 + 3, held and 1 or 0)
    end
  end
  pmem(24, touch(-1) == nil and 1 or 0)
end
function _draw() cls(0) end
`;

function load(M, files) {
  M._moy_web_reset();
  for (const [name, text] of Object.entries(files)) {
    const data = Buffer.from(text);
    const p = M._malloc(data.length + 1);
    M.HEAPU8.set(data, p);
    M.HEAPU8[p + data.length] = 0;
    const np = M._malloc(name.length + 1);
    M.stringToUTF8(name, np, name.length + 1);
    M._moy_web_file(np, p, data.length);
    M._free(np);
    M._free(p);
  }
  return M._moy_web_boot(0);
}

function manifest(extra) {
  return JSON.stringify(Object.assign({ format: "moy-2", title: "touch", input: ["touch"] }, extra));
}

let bad = 0;
const fail = (s) => { console.log("FAIL " + s); bad++; };

for (const c of cases) {
  const M = await createMoy();
  const canvas = c.canvas ? c.canvas.join("x") : "320x240";
  if (load(M, { "manifest.json": manifest({ canvas }), "main.lua": MAIN }) !== 0) {
    fail(c.name + ": boot: " + M.UTF8ToString(M._moy_web_error()));
    continue;
  }
  const pm = () => new Int32Array(M.HEAPU8.buffer, M._moy_web_pmem(), 25);
  let was = new Map();                         // id -> [x, y] down at the last tick
  let ptr = [0, 0];                            // touch(0)'s last place
  for (let n = 0; n < c.ticks.length; n++) {
    const t = c.ticks[n];
    const now = new Map(t.down.map(([id, x, y]) => [id, [x, y]]));
    for (const [id, [x, y]] of was) if (!now.has(id)) M._moy_web_contact(id, x, y, 0);
    for (const [id, x, y] of t.down) M._moy_web_contact(id, x, y, 1);
    for (const [id, x, y] of t.taps) { M._moy_web_contact(id, x, y, 1); M._moy_web_contact(id, x, y, 0); }
    was = now;
    const r = M._moy_web_frame(1 / 30, n * 33);
    if (r !== 0) { fail(c.name + ", tick " + n + ": " + M.UTF8ToString(M._moy_web_error())); break; }
    const p = pm();
    const got = [];
    for (let i = 0; i < 5; i++)
      got.push(p[i * 4] === -1 ? null : [p[i * 4], p[i * 4 + 1], !!p[i * 4 + 2], !!p[i * 4 + 3]]);
    const want = t.touch.slice();
    if (want[0] === null) want[0] = [ptr[0], ptr[1], false, false];
    if (got[0]) ptr = [got[0][0], got[0][1]];
    if (JSON.stringify(got) !== JSON.stringify(want)) {
      fail(c.name + ", tick " + n + ": got " + JSON.stringify(got) + ", want " + JSON.stringify(want));
      break;
    }
    if (p[20] !== -1 || p[24] !== 1) { fail(c.name + ": touch(5) or touch(-1) is not nil"); break; }
  }
}

/* needs: refused before it runs by a page with fewer touches, named. */
const needs2 = { "manifest.json": manifest({ needs: { touch: 2 } }), "main.lua": MAIN };
{
  const M = await createMoy();
  if (load(M, needs2) === 0) fail("a page reading 1 touch boots a cart that needs 2");
  else if (!/needs a multi-touch screen: it is played with 2 fingers on the screen at once, and this page reads 1 /.test(M.UTF8ToString(M._moy_web_error())))
    fail("the refusal does not name the need: " + M.UTF8ToString(M._moy_web_error()));
  else if (M._moy_web_running()) fail("a refused cart is running");
}
{
  const M = await createMoy();
  M._moy_web_touches(2);
  if (load(M, needs2) !== 0) fail("a page reading 2 touches refuses a cart that needs 2: "
                                  + M.UTF8ToString(M._moy_web_error()));
  M._moy_web_touches(5);
  const five = { "manifest.json": manifest({ needs: { touch: 5 } }), "main.lua": MAIN };
  if (load(M, five) !== 0) fail("a page reading 5 touches refuses a cart that needs 5");
}

console.log("touch-web: " + cases.length + " cases and needs" + (bad ? ", " + bad + " failed" : ", every answer"));
process.exit(bad ? 1 : 0);
