-- SPEC.md 9.1: a Lua cart's files, over two runs on one store. Every check
-- is an assert, so a host that answers wrong stops the cart with the line
-- that failed; a cart that passes paints the screen 11.

local function same(got, want)
  assert(#got == #want, "listed " .. table.concat(got, ",") .. "; want "
         .. table.concat(want, ","))
  for i = 1, #want do
    assert(got[i] == want[i], "listed " .. tostring(got[i]) .. " at " .. i
           .. "; want " .. want[i])
  end
end

local deep = "saves/" .. string.rep("b", 58)       -- 64 bytes: the longest

local function first_run()
  -- the files the cart shipped
  assert(read("options.cfg") == "volume=5")
  assert(read("readme.txt") == "not yours")
  assert(read("readme.txt", 4) == "yours")
  assert(read("readme.txt", 4, 2) == "yo")
  assert(read("readme.txt", 9) == "")                -- at the end
  assert(read("readme.txt", 0, 0) == "")
  assert(read("missing.txt") == "")
  assert(read("../readme.txt") == "")
  assert(read("saves//slot0.sav") == "")
  assert(read("/readme.txt") == "")
  assert(read("saves\\slot0.sav") == "")

  -- what write refuses: -1, and nothing is written
  assert(write("readme.txt", "mine") == -1)          -- not declared
  assert(write("Saves/x.sav", "x") == -1)            -- bytes, not letters
  assert(write("saves/", "x") == -1)                 -- the folder itself
  assert(write("saves/../options.cfg", "x") == -1)
  assert(write("saves/" .. string.rep("b", 59), "x") == -1)   -- 65 bytes
  assert(write("options.cfg/x", "x") == -1)
  assert(read("readme.txt") == "not yours")

  -- the quota: one file is at most 1 MiB, refused before storage
  assert(write("saves/big.bin", string.rep("x", 1048577)) == -2)
  assert(read("saves/big.bin") == "")

  -- writes, read back
  assert(write("options.cfg", "volume=9!") == 0)
  assert(read("options.cfg") == "volume=9!")
  assert(write(deep, "deep") == 0)
  assert(read(deep) == "deep")
  assert(write("saves/slot1.sav", string.pack("<i4i4", 7, -300)) == 0)
  local level, coins = string.unpack("<i4i4", read("saves/slot1.sav"))
  assert(level == 7 and coins == -300)
  assert(write("saves/slot2.sav", "") == 0)          -- empty, and still listed
  assert(write("saves/sub/deep.sav", "deep") == 0)
  assert(write("saves/Case.sav", "C") == 0)
  assert(write("saves/case.sav", "ca") == 0)         -- a different file
  assert(read("saves/Case.sav") == "C" and read("saves/case.sav") == "ca")
  assert(write("saves/slot0.sav", "WRITTEN0!") == 0) -- shadows the shipped one
  assert(read("saves/slot0.sav") == "WRITTEN0!")
  assert(write("saves/bin.sav", "a\0b\255") == 0)    -- bytes, NUL included
  assert(read("saves/bin.sav") == "a\0b\255")

  -- erase
  assert(write("saves/tmp.sav", "d") == 0)
  assert(erase("saves/tmp.sav") == 0)
  assert(erase("saves/tmp.sav") == -1)               -- no written copy
  assert(read("saves/tmp.sav") == "")
  assert(erase("readme.txt") == -1)                  -- not writable

  -- list_files: bytewise, each path once, a prefix of bytes
  same(list_files("saves/"), {"saves/Case.sav", deep, "saves/bin.sav", "saves/case.sav",
                        "saves/slot0.sav", "saves/slot1.sav", "saves/slot2.sav",
                        "saves/sub/deep.sav"})
  same(list_files("saves/s"), {"saves/slot0.sav", "saves/slot1.sav", "saves/slot2.sav",
                         "saves/sub/deep.sav"})
  same(list_files("saves/x"), {})
  same(list_files("readme"), {"readme.txt"})
  local all = list_files()
  same(list_files(""), all)
  local seen = {}
  for _, p in ipairs(all) do seen[p] = true end
  assert(seen["main.lua"] and seen["manifest.json"] and seen["options.cfg"]
         and seen["saves/slot0.sav"] and seen[deep])

  assert(write("saves/run", "1") == 0)
end

local function second_run()
  -- what the first run left, as after a restart
  assert(read("options.cfg") == "volume=9!")
  assert(read(deep) == "deep")
  local level, coins = string.unpack("<i4i4", read("saves/slot1.sav"))
  assert(level == 7 and coins == -300)
  assert(read("saves/bin.sav") == "a\0b\255")
  assert(read("saves/tmp.sav") == "")
  same(list_files("saves/slot"), {"saves/slot0.sav", "saves/slot1.sav", "saves/slot2.sav"})

  -- erase brings the shipped file back
  assert(erase("options.cfg") == 0)
  assert(read("options.cfg") == "volume=5")
  assert(erase("saves/slot0.sav") == 0)
  assert(read("saves/slot0.sav") == "shipped0")
  same(list_files("saves/slot0"), {"saves/slot0.sav"})
  assert(erase("saves/slot2.sav") == 0)
  same(list_files("saves/slot"), {"saves/slot0.sav", "saves/slot1.sav"})
  assert(write("saves/run", "2") == 0)
end

function _init()
  local run = read("saves/run")
  if run == "" then first_run()
  else
    assert(run == "1", "a third run: the store was not fresh")
    second_run()
  end
end

function _draw()
  cls(11)
end
