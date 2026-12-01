-- touch(i) through the Lua binding (SPEC.md 7.3), against run_cart's
-- scripted contact: `--touch 2:41:42@1-2` holds slot 2 at (41, 42) over
-- frames 1 and 2, tapped on frame 1. The cart errors, by name, on a wrong
-- answer, and run_cart then exits non-zero.

local frame = 0

local function want(what, ok)
  if not ok then error(what .. " (frame " .. frame .. ")") end
end

function _update()
  want("touch() is touch(0): no pointer, nil", touch() == nil and touch(0) == nil)
  want("touch(1): no contact in slot 1, nil", touch(1) == nil)
  want("touch(-1) and touch(5): no such slot, nil", touch(-1) == nil and touch(5) == nil)
  local x, y, tapped, held = touch(2)
  if frame == 1 or frame == 2 then
    want("touch(2): the contact's place", x == 41 and y == 42)
    want("touch(2): tapped on its first tick only", tapped == (frame == 1))
    want("touch(2): held", held == true)
  else
    want("touch(2): nil when no contact holds slot 2", x == nil)
  end
  frame = frame + 1
end

function _draw()
  cls(0)
end
