;; A level-2 module that plays a sound: it imports sfx at the one type level 2
;; had, sfx(n, chan) -> (i32 i32), and nothing of level 3. It must load on a
;; level-3 host and its sound reach the host whole: sfx(7, -1, 0, 0).
(module
  (import "moy" "sfx" (func $sfx (param i32 i32)))

  (memory (export "memory") 1 1)

  (func (export "_init"))

  (func (export "_update") (param f32)
    (call $sfx (i32.const 7) (i32.const -1)))

  (func (export "_draw"))
)
