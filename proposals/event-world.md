# Proposal: a 2D event world, as an optional extension

**Status: a draft, open.** The reference console has one as its own vendor
extension, `moybyte.world` (moybyte#461), marked a preview there. This says what a
standard extension would be, what evidence there is, and what has to be settled
before it is one. Until then SPEC.md §10 stands as it is: there are no standard
extensions, and a cart that uses `moybyte.world` is that console's.

## What it is

A cart says what kinds of thing there are and what happens when they meet. The
host holds the actors, moves them, finds the meetings and calls the cart's
functions, in one order, once a tick.

```lua
world.kind("star", {tile=2, body="area", leave="event"})
world.kind("basket", {tile=1, w=16})

on("star", "touch", "basket", function(self, basket)
  stage.score = stage.score + 1
  self.y = -20
end)
```

Everything it does a cart can do with `spr`, `mget` and arithmetic. What a host
adds is one tested step in whole numbers, which every cart otherwise writes
again: contacts as edges, fractional speeds, walls, timers, a digest two
consoles can compare.

## Why it is an extension and not core

§10's test is a capability whose absence a cart cannot be shielded from. A cart's
rules are its handlers: without the world nothing moves and no handler runs, so no
fallback can be told to a cart as a neutral value. Core loses nothing by a host
that has none, and §1's bar, small enough to put on anything, stays where it is.

Its step touches no pixel and no verb's meaning. A cart without the declaration
sees none of its names.

## The surface

- **The declaration.** The extension in `"extensions"`, and one manifest object:
  `actors` and `events` (caps, 1 to 1024, 256 by default), `solid` (the tile flag
  that is a wall, 0), `view` (`"top"`, or `"side"`, where gravity pulls +y) and
  `bounds` (`[x, y, w, h]`; the tilemap, else the canvas). A game at a fixed rate
  of 30 or 60 only.
- **Four bare names**, `on`, `spawn`, `send` and `stage`, and one table, `world`:
  `kind`, `each`, `count`, `nearest`, `within`, `cast`, `solid`, `top`, `on_floor`,
  `turn`, `forward`, `face`, `later`, `every`, `pause`, `step`, `reset`. The scene
  verbs a console may have beside it (`touching`, `move_actor`, `remove_actor`,
  `load_scene`, `draw_scene`) are not core today; a standard world needs them, or
  puts them under `world` too.
- **An actor** has `x y vx vy tile flip hidden turn player size rot say gravity`, and
  `tag cx cy live solid` only read. A kind's other names are the cart's own fields.
- **Nine events**: `start`, `timer`, `land`, `bump`, `leave`, `touch`, `untouch`,
  `press`, `receive`.
- **A compiled cart** (§16) imports the same verbs from the module the extension
  names, and exports one function the host calls for each event. A function does
  not cross that boundary, so the cart gives each handler a number.

## What a specification has to fix

Two hosts agree on a world only if they agree on every one of these. The
reference is C with no VM in it (moybyte's `native/moy_world/moy_world.c`), about
2,100 lines, written to be moved here.

1. **Numbers.** Positions, sizes and speeds are int32 in 1/256 pixel, a script's
   number rounded half away from zero as it is written. A speed is pixels a
   second, its remainder carried, so 30 and 60 ticks go one distance. An angle is
   a whole number, 128 to a degree, over a table that is part of the contract.
2. **The step**: starts, timers, motion in slot order, x then y, 8 pixels at most
   between two looks at the map, contacts, presses, messages of the tick before.
3. **The order of the calls**: by class, then slot, then a kind before its groups
   before the stage. An actor removed on the way hears nothing more.
4. **Slots**: the lowest free one first, freed at the tick's end. A kept actor
   that is gone reads as removed and never as another.
5. **The ends of things**: what a full world, a full queue, a 1,024th actor and a
   name nobody declared do, in the same words on every host.
6. **The digest** of all of the above, which is what conformance compares.

## Evidence

- One cart in Python, Lua and C whose digests are equal after each of 600 ticks
  with buttons pressed, its frames equal too. The Python and Lua ones run to the
  host's digests on an ESP32-S3 console.
- A match of two consoles over a link that loses packets, held to one digest
  while the pace goes from 60 ticks a second to 30.
- Three games moved to it from the plain verbs and compared with what they were:
  a platformer, a catching game, and an arcade game for one or two.

The numbers are in moybyte#461.

## Open

1. **The name.** `world` for a standard extension, with its manifest field beside
   it at the top level, or something longer: `world` is a word a cart may use, and
   a second world (3D) is planned on the reference console.
2. **A release of use first.** The surface is a preview and has had one author's
   games on it. It should not be proposed for promotion before others have.
3. **Which face is the reference for a loop.** A script's `world.each` asks as it
   goes; a compiled cart's fills an array. Both are right for their cart, and a
   specification has to say so or choose.
4. **The looks.** `size`, `rot` and `say` came from the block editor. They are
   drawing alone, and could stay a console's own.
5. **Conformance.** Traces of digests, tick by tick, are the natural form. They
   would be the first conformance files here that are not pixels.
6. **Python.** The specification's scripts are Lua. `@on(...)` over a function is
   the reference console's Python and stays there.
