;; sfx as a module built before level 3 imports it, sfx(n, chan) -> (i32 i32),
;; beside sfx_part(n, chan, offset, length): each _update plays sfx 3 on
;; channel 1 and then steps 5 to 11 of sfx 4 on channel 2. The harness
;; (wasm_test.c) holds the host's sfx hook to sfx(3, 1, 0, 0) and
;; sfx(4, 2, 5, 6).
(module
  (import "moy" "sfx" (func $sfx (param i32 i32)))
  (import "moy" "sfx_part" (func $sfx_part (param i32 i32 i32 i32)))

  (memory (export "memory") 1 1)

  (func (export "_init"))

  (func (export "_update") (param f32)
    (call $sfx (i32.const 3) (i32.const 1))
    (call $sfx_part (i32.const 4) (i32.const 2) (i32.const 5) (i32.const 6)))

  (func (export "_draw"))
)
