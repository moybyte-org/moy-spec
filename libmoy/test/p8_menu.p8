pico-8 cartridge // http://www.pico-8.com
version 42
__lua__
-- menuitem's PICO-8 forms: a label alone keeps the callback, no index inside
-- a callback is the row chosen, the bits past the index are a button mask.
on=false
got=0
function _init()
 menuitem(1|0x300,"shake: off",function(b)
  on=not on
  if (b&32>0) got+=1
  menuitem(nil,"shake: "..(on and "on" or "off"))
  return true
 end)
 menuitem(2,"gone",function() got+=100 end)
 menuitem(2)
 menuitem(3,"rows",function() got+=10 end)
 menuitem(3,"rows again")
 -- a music row's label asks stat(57), a boolean
 music(0)
 if (stat(57)==true) got+=1
 music(-1)
 if (stat(57)) got+=100
end
function _update()
end
function _draw()
 cls(on and 11 or 8)
 rectfill(0,0,got,0,7)
end
