/* A cart's files on a filesystem (SPEC.md 9.1, 16.6, 16.12): its own folder
 * for `read`, and its writable files in a folder of their own -- what a host
 * hands moy_wasm's `read`, `written`, `write`, `erase` and `list`
 * (include/moy_wasm.h) for a compiled cart, and moy_host's fields of the same
 * names (include/moy.h) for a Lua cart. The desktop player keeps a cart's
 * files with it, and libmoy's harnesses when they play a conformance scene.
 *
 *   moy_files *files = moy_files_open(dir, cart);   // dir NULL: none kept
 *   moy_files_bind(files, &w);                      // a compiled cart, or
 *   moy_files_bind_host(files, &con.host);          // a Lua cart
 *   ...the cart runs...
 *   moy_files_close(files);
 *
 * ONE FOLDER PER CART, FLAT. A written path is one file in `dir`, named by its
 * key (moy_files_key), so a path's slashes make no folders and a path cannot
 * be a file and a folder at once. The key keeps a-z, 0-9, '_', '-' and an
 * inner '.', and writes every other byte as '%' and two lowercase hex digits:
 * a key is lowercase and portable, so a case-insensitive filesystem still
 * keeps "Save" and "save" apart, and every key decodes back to its path for
 * `list`. At 64 bytes a path's key is at most 192 characters.
 *
 * A WRITE IS ATOMIC. It goes to "<key>~part", which becomes "<key>~done" once
 * it is whole and synced, and then replaces "<key>". A key never holds '~',
 * so neither name is a written file. Opening the folder finishes what a crash
 * left: a "~done" replaces its file, a "~part" goes.
 *
 * `list` is the cart's folder, every file at any depth, and the written files
 * together, sorted and each path once. The listing is built on the first
 * `list` and kept until a write or an erase changes the files.
 */

#ifndef MOY_FILES_H_INCLUDED
#define MOY_FILES_H_INCLUDED

#include <stddef.h>

#include "moy.h"

typedef struct moy_files moy_files;
struct moy_wasm;

/* The written files kept in `dir`, which is made the first time a file is
 * written, and the files of the cart in folder `cart`, which `list` walks.
 * With `dir` NULL nothing is kept: every write fails, and `list` answers the
 * cart's folder alone. NULL when out of memory. */
moy_files *moy_files_open(const char *dir, const char *cart);

/* Point the binding's file fields -- `read` and the written files -- at
 * these files. `writable` is left as the host set it. moy_files_bind is
 * compiled where moy_wasm is (MOY_WASM or MOY_WASM_JS). */
void moy_files_bind(moy_files *f, struct moy_wasm *w);
void moy_files_bind_host(moy_files *f, moy_host *h);

/* Free the store. Safe on NULL. */
void moy_files_close(moy_files *f);

/* The file name `path` is kept under, into `out`: its length, or -1 when it
 * does not fit `n` bytes with its NUL. */
int moy_files_key(const char *path, char *out, size_t n);

#endif
