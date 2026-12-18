/* moy-web -- the browser moy console, as WebAssembly.
 *
 * The third port, and the same shape as the other two: pixels out, buttons in,
 * a clock, persistence. Read port/sdl2/main.c first -- this is that file with a
 * page where the window was, and the differences are only the ones the platform
 * forces.
 *
 * WHAT THE PLATFORM FORCES, and therefore what is worth reading here:
 *
 *   The loop is INVERTED. A browser will not let a program block, so there is
 *   no `while (running)` -- JS owns requestAnimationFrame and calls
 *   moy_web_frame() once per tick. Every entry point below exists because of
 *   that one fact.
 *
 *   The cart arrives as BYTES, not paths. There is no filesystem, so the page
 *   fetches the cart and hands each file over by name (moy_web_file). The
 *   loaders are otherwise the same parsers the other ports use.
 *
 *   Colour resolves HERE, not in JS. 76,800 palette lookups a frame is the one
 *   loop worth keeping on this side of the boundary; the page just uploads the
 *   RGBA the console hands it.
 *
 *   A compiled cart ("runtime": "wasm") is a SIBLING module. The page
 *   instantiates its main.wasm with the browser's engine and adapts its
 *   imports onto libmoy's wasm binding (cart.c, page/cart.js), and the page
 *   calls its hooks, because only the page holds the instance. This file
 *   boots it like any cart and brackets each frame (moy_web_wasm_tick and
 *   moy_web_wasm_present).
 *
 * WHAT IS NOT DIFFERENT is the important part: the raster, the font, the
 * palette, the sheet, the map, the verb table and the sandbox are libmoy's,
 * identical to the ones an ESP32 links. The browser is a platform like any
 * other, which is the claim this file exists to make good on.
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <emscripten.h>

#include "lua.h"
#include "lauxlib.h"

#include "moy.h"
#include "../moy_manifest.h"
#include "cart.h"

/* The cart's own 64-colour table (SPEC.md 2.2), when it ships one: these
 * loaders resolve an index to a colour themselves, so a cart palette has to
 * reach the pixel-out path or it may as well not be in the manifest. */
static unsigned char cart_pal[64 * 3];
static int cart_pal_ok;
#include "moy_audio.h"

#define KEEP EMSCRIPTEN_KEEPALIVE

/* SPEC.md 8: 44100 is what the synth's own tests run at and what the desktop
 * port opens. The page resamples to whatever its AudioContext actually runs at,
 * continuously, so this number does not have to match anyone's hardware. */
#define AUDIO_RATE 44100
/* One second of headroom. The page asks for what it is short of, never more. */
#define AUDIO_MAX  AUDIO_RATE
/* The most a compiled cart may take to load: its memory and its module. */
#define WASM_LIMIT ((uint64_t)1024 * 1024 * 1024)

static uint8_t  frame[MOY_W * MOY_H];
static uint8_t  sheet_pix[MOY_SHEET_W * MOY_SHEET_H];
static uint8_t  map_cells[MOY_MAP_MAX * MOY_MAP_MAX];
static uint8_t  flag_bytes[MOY_FLAGS];
static uint8_t  p8_mem[MOY_P8_MEM];
static uint8_t  p8_rom[MOY_P8_ROM];
static moy_p8   p8;
static uint32_t rgba[MOY_W * MOY_H];
static int32_t  pmem_slots[256];

static moy_canvas  canvas;
static moy_sheet   sheet;
static moy_map     map;
static moy_console con;
static moy_bank    bank;
static moy_audio   audio;
static lua_State  *L;

static int cw = MOY_W, ch = MOY_H;
static int fps = 30;
static int running = 0;
static int is_wasm = 0;
static void *binding = NULL;             /* the compiled cart's, from cart.c */
static char module_name[MOY_NAME_MAX];
static char writable[1024];              /* the cart's, moy_wasm's form */
static int pmem_dirty = 0;
static char title[128] = "moy";
static char errmsg[512];

/* -- the cart, as named blobs -------------------------------------------- */
/* A page has no filesystem to point at, so it hands the files over one at a
 * time before boot, by their path in the cart's folder. A fixed table: a Lua
 * cart is a manifest, its scripts and a handful of assets (SPEC.md 3), and a
 * compiled cart may carry data files its `read` reaches. */

#define MAX_FILES 256

typedef struct { char name[256]; char *data; long len; } cart_file;
static cart_file files[MAX_FILES];
static int nfiles = 0;

static void files_clear(void)
{
    int i;
    for (i = 0; i < nfiles; i++) free(files[i].data);
    nfiles = 0;
}

static const char *cart_get(const char *name, long *len)
{
    int i;
    for (i = 0; i < nfiles; i++)
        if (!strcmp(files[i].name, name)) {
            if (len) *len = files[i].len;
            return files[i].data;
        }
    return NULL;
}

/* Called once per cart file before moy_web_boot. `data` is copied: the page is
 * free to reuse its buffer, and a cart that reloads (the dev server's watch)
 * calls moy_web_reset first. */
KEEP int moy_web_file(const char *name, const char *data, int len)
{
    cart_file *f;
    if (nfiles >= MAX_FILES || len < 0) return 1;
    f = &files[nfiles];
    snprintf(f->name, sizeof f->name, "%s", name);
    f->data = malloc((size_t)len + 1);
    if (!f->data) return 1;
    memcpy(f->data, data, (size_t)len);
    f->data[len] = 0;
    f->len = len;
    nfiles++;
    return 0;
}

/* A cart's `read`: its own files, from the table above. The binding has
 * already held the name inside the cart's folder. */
static uint32_t h_read(void *u, const char *name, uint32_t offset,
                       uint8_t *dst, uint32_t len)
{
    long n = 0;
    const char *data = cart_get(name, &n);
    uint32_t left;
    (void)u;
    if (!data || n <= 0 || (unsigned long)n <= offset) return 0;
    left = (uint32_t)((unsigned long)n - offset);
    if (len == 0) return left;
    if (len > left) len = left;
    memcpy(dst, data + offset, len);
    return len;
}

/* -- a cart's written files (SPEC.md 9.1, 16.12) -------------------------- */
/* The page keeps them, per cart (Module.moyFiles: page/cart.js's
 * storageFiles, over localStorage). A path crosses as its bytes, one
 * character each, so every path the rule allows is kept as it is. */

EM_JS(int, web_written, (const char *path, uint32_t offset, uint8_t *dst, uint32_t len), {
    const f = Module.moyFiles;
    let p = "";
    for (let i = path; HEAPU8[i]; i++) p += String.fromCharCode(HEAPU8[i]);
    const b = f ? f.get(p) : null;
    if (!b) return -1;
    offset >>>= 0; len >>>= 0;
    if (offset >= b.length) return 0;
    const left = b.length - offset;
    if (len === 0) return left;
    const n = Math.min(len, left);
    HEAPU8.set(b.subarray(offset, offset + n), dst);
    return n;
});

EM_JS(int, web_write, (const char *path, const uint8_t *data, uint32_t len), {
    const f = Module.moyFiles;
    let p = "";
    for (let i = path; HEAPU8[i]; i++) p += String.fromCharCode(HEAPU8[i]);
    return f ? f.put(p, HEAPU8.slice(data, data + (len >>> 0))) : -3;
});

EM_JS(int, web_erase, (const char *path), {
    const f = Module.moyFiles;
    let p = "";
    for (let i = path; HEAPU8[i]; i++) p += String.fromCharCode(HEAPU8[i]);
    return f ? f.del(p) : -1;
});

/* Every written path, each NUL-terminated and the last followed by an empty
 * one, in a block the caller frees; NULL for none. */
EM_JS(char *, web_written_names, (void), {
    const f = Module.moyFiles;
    const names = f ? f.names() : [];
    if (!names.length) return 0;
    let n = 1;
    for (const p of names) n += p.length + 1;
    const out = _malloc(n);
    let o = out;
    for (const p of names) {
        for (let i = 0; i < p.length; i++) HEAPU8[o++] = p.charCodeAt(i) & 255;
        HEAPU8[o++] = 0;
    }
    HEAPU8[o] = 0;
    return out;
});

static int32_t h_written(void *u, const char *path, uint32_t offset, uint8_t *dst, uint32_t len)
{
    (void)u;
    return web_written(path, offset, dst, len);
}

static int listed_stale = 1;

static int32_t h_write(void *u, const char *path, const uint8_t *data, uint32_t len)
{
    int32_t r;
    (void)u;
    r = web_write(path, data, len);
    if (r == 0) listed_stale = 1;
    return r;
}

static int32_t h_erase(void *u, const char *path)
{
    int32_t r;
    (void)u;
    r = web_erase(path);
    if (r == 0) listed_stale = 1;
    return r;
}

/* `list`: the cart's files and the written ones, sorted and each path once,
 * built on the first list after anything changed. */
static char **listed;
static size_t n_listed;

static void listed_free(void)
{
    size_t i;
    for (i = 0; i < n_listed; i++) free(listed[i]);
    free(listed);
    listed = NULL;
    n_listed = 0;
    listed_stale = 1;
}

static int by_bytes(const void *a, const void *b)
{
    return strcmp(*(char *const *)a, *(char *const *)b);
}

static void listed_add(const char *name)
{
    size_t n = strlen(name) + 1;
    char *d = (char *)malloc(n);
    if (!d) return;
    memcpy(d, name, n);
    listed[n_listed++] = d;
}

static void listed_build(void)
{
    char *w = web_written_names();
    const char *p;
    size_t cap = (size_t)nfiles, i, o;
    listed_free();
    for (p = w; p && *p; p += strlen(p) + 1) cap++;
    listed = (char **)malloc((cap ? cap : 1) * sizeof *listed);
    if (listed) {
        for (i = 0; i < (size_t)nfiles; i++) listed_add(files[i].name);
        for (p = w; p && *p; p += strlen(p) + 1) listed_add(p);
        if (n_listed) qsort(listed, n_listed, sizeof *listed, by_bytes);
        for (i = o = 0; i < n_listed; i++) {
            if (o && !strcmp(listed[o - 1], listed[i])) { free(listed[i]); continue; }
            listed[o++] = listed[i];
        }
        n_listed = o;
    }
    free(w);
    listed_stale = 0;
}

static int32_t h_list(void *u, const char *prefix, uint32_t index, uint8_t *dst, uint32_t len)
{
    size_t lo = 0, hi, plen = strlen(prefix), n;
    const char *name;
    (void)u;
    if (listed_stale) listed_build();
    hi = n_listed;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        if (strcmp(listed[mid], prefix) < 0) lo = mid + 1;
        else hi = mid;
    }
    if (lo + index >= n_listed) return -1;
    name = listed[lo + index];
    if (strncmp(name, prefix, plen) != 0) return -1;
    n = strlen(name);
    memcpy(dst, name, n < len ? n : len);
    return (int32_t)n;
}

/* -- asset parsing (SPEC.md 3.2, 3.3) ------------------------------------ */

static int hexval(int c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static void load_sheet(void)
{
    long n = 0, i;
    const char *t = cart_get("sprites.moygfx", &n);
    int x = 0, y = 0;
    memset(sheet_pix, 0, sizeof sheet_pix);
    if (!t) return;                          /* optional (SPEC.md 3) */
    for (i = 0; i < n; i++) {
        int c = (unsigned char)t[i], v;
        if (c == '\n') { if (x) { y++; x = 0; } continue; }
        if (c == '\r') continue;
        v = hexval(c);
        if (v >= 0 && y < MOY_SHEET_H && x < MOY_SHEET_W)
            sheet_pix[y * MOY_SHEET_W + x] = (uint8_t)v;
        x++;
    }
}

/* flags.moyflags (SPEC.md 3.5): hex byte pairs in tile order, whitespace
 * ignored; absent or short leaves the rest zero. */
/* SPEC.md 8.4: the clips the bank names, each read from the cart into its
 * slot of one fixed pool (little-endian on disk, so byte by byte) and attached.
 * A missing file stays silent. Call after every moy_bank_parse. */
static int16_t clip_pool[MOY_A_CLIP_FILES][MOY_A_CLIP_FRAMES];
static void load_clips(void)
{
    const char *names[MOY_A_CLIP_FILES];
    int k, nclips = moy_bank_clips(&bank, names, MOY_A_CLIP_FILES);
    for (k = 0; k < nclips; k++) {
        long n = 0, i, frames;
        const unsigned char *b = (const unsigned char *)cart_get(names[k], &n);
        if (!b) continue;
        frames = n / 2 > MOY_A_CLIP_FRAMES ? MOY_A_CLIP_FRAMES : n / 2;
        for (i = 0; i < frames; i++)
            clip_pool[k][i] = (int16_t)(b[2 * i] | b[2 * i + 1] << 8);
        moy_bank_clip(&bank, names[k], clip_pool[k], (uint32_t)frames);
    }
}

static void load_flags(void)
{
    long n = 0, i = 0;
    const char *t = cart_get("flags.moyflags", &n);
    int k = 0;
    memset(flag_bytes, 0, sizeof flag_bytes);
    if (!t) return;
    while (i + 1 < n && k < MOY_FLAGS) {
        int hi, lo;
        while (i < n && (t[i] == ' ' || t[i] == '\n' || t[i] == '\r')) i++;
        if (i + 1 >= n) break;
        hi = hexval((unsigned char)t[i++]);
        lo = hexval((unsigned char)t[i++]);
        if (hi < 0 || lo < 0) break;
        flag_bytes[k++] = (uint8_t)((hi << 4) | lo);
    }
}

static void load_map(void)
{
    long n = 0, i = 0;
    const char *t = cart_get("map.moymap", &n);
    int w = 0, h = 0, y, x;
    memset(map_cells, 0, sizeof map_cells);
    moy_map_init(&map, map_cells, 20, 15);
    if (!t) return;                          /* optional */
    /* "<w> <h>" then w*h hex byte pairs, whitespace-insensitive -- the same
     * grammar the other ports read with fscanf, hand-walked because there is no
     * FILE* here. */
    while (i < n && (t[i] == ' ' || t[i] == '\n' || t[i] == '\r')) i++;
    while (i < n && t[i] >= '0' && t[i] <= '9') w = w * 10 + (t[i++] - '0');
    while (i < n && (t[i] == ' ' || t[i] == '\n' || t[i] == '\r')) i++;
    while (i < n && t[i] >= '0' && t[i] <= '9') h = h * 10 + (t[i++] - '0');
    if (w < 1 || h < 1 || w > MOY_MAP_MAX || h > MOY_MAP_MAX) return;
    for (y = 0; y < h; y++) {
        for (x = 0; x < w; x++) {
            int hi, lo;
            while (i < n && (t[i] == ' ' || t[i] == '\n' || t[i] == '\r')) i++;
            if (i + 1 >= n) { y = h; break; }
            hi = hexval((unsigned char)t[i++]);
            lo = hexval((unsigned char)t[i++]);
            if (hi < 0 || lo < 0) { y = h; break; }
            map_cells[y * w + x] = (uint8_t)((hi << 4) | lo);
        }
    }
    moy_map_init(&map, map_cells, w, h);
}

/* -- the host (SPEC.md 7.3, 9) ------------------------------------------- */
/* The page writes into these and the console reads them, which is the whole of
 * the input path: no events cross the boundary, only state. */

static uint8_t held[MOY_BTN_COUNT];
static uint8_t prev[MOY_BTN_COUNT];
static int key_down[256], key_edge[256], key_last;
static int text_mode = 0;
static double now_ms = 0;

static int h_btn(void *u, moy_button b, int player)
{
    (void)u;
    /* SPEC.md 7.3: slot 0 is this console's controls; a higher slot on a
     * one-controller machine is always false, so a two-player cart can ask
     * players() and adapt rather than be refused at load. */
    if (player != 0 || b >= MOY_BTN_COUNT) return 0;
    return held[b];
}

static int h_btnp(void *u, moy_button b, int player)
{
    (void)u;
    if (player != 0 || b >= MOY_BTN_COUNT) return 0;
    return held[b] && !prev[b];              /* SPEC.md 12.2: no autorepeat */
}

static int h_players(void *u) { (void)u; return 1; }
static uint32_t h_time(void *u) { (void)u; return (uint32_t)now_ms; }
static int32_t h_pmem_get(void *u, int s) { (void)u; return pmem_slots[s]; }

static void h_pmem_set(void *u, int s, int32_t v)
{
    (void)u;
    pmem_slots[s] = v;
    /* SPEC.md 9 lets a host defer the write but requires it to land before the
     * cart exits. The page persists to localStorage, which is synchronous and
     * not free, so this marks rather than writes and the loop drains it once a
     * frame. */
    pmem_dirty = 1;
}

static void h_quit(void *u) { (void)u; running = 0; }

/* -- touch slots (SPEC.md 7.3) -------------------------------------------- */
/* The page hands over every pointer on the canvas while it is pressed -- a
 * mouse button, a pen, each finger -- as a CONTACT by its pointerId
 * (moy_web_contact), and the idle mouse's place (moy_web_hover). Each tick
 * deals them into touch(0), the pointer, and slots 1..4, as moycore's Input
 * does (its set_contacts holds the model; conformance/touch.json its cases):
 *
 *   - the pointer follows a contact that presses while it is free, to that
 *     contact's lift, and then stays where it lifted, not held;
 *   - every other contact takes the lowest free slot of 1..4 to its lift, and
 *     one that finds none is not the cart's until it lifts;
 *   - a contact that pressed and lifted between two ticks is there for one
 *     tick, tapped and not held, so a quick tap is never lost to a slow tick;
 *   - a slot's place is clamped to the canvas.
 *
 * A browser always has a pointer, so touch(0) always answers. */
#define WEB_SLOTS    5          /* touch(0) .. touch(4) */
#define WEB_CONTACTS 16         /* pointers down at once this page follows */

typedef struct { int id, x, y; } web_contact;

static web_contact down_c[WEB_CONTACTS];  /* down now, in the order they pressed */
static int down_seen[WEB_CONTACTS];       /* a tick has dealt it */
static int n_down;
static web_contact taps_c[WEB_CONTACTS];  /* pressed and lifted since the last tick */
static int n_taps;
static web_contact refused_c[WEB_CONTACTS]; /* found no slot: not the cart's to its lift */
static int n_refused;

static int ptr_x, ptr_y, ptr_held, ptr_was_held, ptr_tapped;
static int ptr_bound, ptr_id;             /* the contact the pointer follows */
static int ptr_tap, ptr_tap_x, ptr_tap_y; /* a tap the pointer takes next tick */

static struct { int used, id, x, y, tapped, held; } slot[WEB_SLOTS];  /* 1..4 */

/* How many touches at once this page reads, for a cart's `needs`: the page
 * says (moy_web_touches), and a browser always has at least its pointer. */
static int page_touches = 1;

static void touch_reset(void)
{
    n_down = n_taps = n_refused = 0;
    ptr_x = ptr_y = ptr_held = ptr_was_held = ptr_tapped = 0;
    ptr_bound = ptr_id = ptr_tap = ptr_tap_x = ptr_tap_y = 0;
    memset(slot, 0, sizeof slot);
}

static int clampi(int v, int lo, int hi) { return v < lo ? lo : v > hi ? hi : v; }

static const web_contact *find(const web_contact *c, int n, int id)
{
    int i;
    for (i = 0; i < n; i++) if (c[i].id == id) return &c[i];
    return NULL;
}

/* A new contact: the pointer when it is free, else the lowest free slot. */
static void take(int id, int x, int y, int is_held)
{
    int k;
    if (!ptr_bound && !ptr_tap && !ptr_held) {
        if (is_held) { ptr_bound = 1; ptr_id = id; ptr_x = x; ptr_y = y; ptr_held = 1; }
        else { ptr_tap = 1; ptr_tap_x = x; ptr_tap_y = y; }
        return;
    }
    for (k = 1; k < WEB_SLOTS; k++)
        if (!slot[k].used) {
            slot[k].used = 1;
            slot[k].id = id;
            slot[k].x = clampi(x, 0, cw - 1);
            slot[k].y = clampi(y, 0, ch - 1);
            slot[k].tapped = 1;
            slot[k].held = is_held;
            return;
        }
    if (is_held && n_refused < WEB_CONTACTS) refused_c[n_refused++] = (web_contact){id, x, y};
}

static int in_slot(int id)
{
    int k;
    for (k = 1; k < WEB_SLOTS; k++) if (slot[k].used && slot[k].id == id) return 1;
    return 0;
}

/* The tick's contacts into the pointer and the slots; then the pointer's edge. */
static void touch_tick(void)
{
    const web_contact *c;
    int i, k, n, was;

    if (ptr_bound) {
        if ((c = find(down_c, n_down, ptr_id)) != NULL) { ptr_x = c->x; ptr_y = c->y; ptr_held = 1; }
        else { ptr_held = 0; ptr_bound = 0; }
    }
    for (k = 1; k < WEB_SLOTS; k++) {
        if (!slot[k].used) continue;
        if ((c = find(down_c, n_down, slot[k].id)) == NULL) { slot[k].used = 0; continue; }
        slot[k].x = clampi(c->x, 0, cw - 1);
        slot[k].y = clampi(c->y, 0, ch - 1);
        slot[k].tapped = 0;
        slot[k].held = 1;
    }
    for (i = n = 0; i < n_refused; i++)
        if (find(down_c, n_down, refused_c[i].id)) refused_c[n++] = refused_c[i];
    n_refused = n;
    for (i = 0; i < n_down; i++) {
        c = &down_c[i];
        down_seen[i] = 1;
        if ((ptr_bound && c->id == ptr_id) || in_slot(c->id) || find(refused_c, n_refused, c->id))
            continue;
        take(c->id, c->x, c->y, 1);
    }
    for (i = 0; i < n_taps; i++) {
        c = &taps_c[i];
        if (!find(down_c, n_down, c->id) && !(ptr_bound && c->id == ptr_id) && !in_slot(c->id))
            take(c->id, c->x, c->y, 0);
    }
    n_taps = 0;

    was = ptr_was_held;
    ptr_was_held = ptr_held;
    ptr_tapped = ptr_held && !was;
    if (ptr_tap) {
        ptr_x = ptr_tap_x;
        ptr_y = ptr_tap_y;
        ptr_held = 0;
        ptr_tapped = 1;
        ptr_tap = 0;
    }
}

/* SPEC.md 7.3: x, y, TAPPED, HELD of slot i, or nil (0) when nothing holds it. */
static int h_touch(void *u, int i, int out[4])
{
    (void)u;
    if (i == 0) {
        out[0] = ptr_x;
        out[1] = ptr_y;
        out[2] = ptr_tapped;
        out[3] = ptr_held;
        return 1;
    }
    if (i < 1 || i >= WEB_SLOTS || !slot[i].used) return 0;
    out[0] = slot[i].x;
    out[1] = slot[i].y;
    out[2] = slot[i].tapped;
    out[3] = slot[i].held;
    return 1;
}

static int h_key(void *u, int code)
{
    (void)u;
    if (code < 0) return key_last;           /* the last typed character */
    return code < 256 ? key_down[code] : 0;
}

static int h_keyp(void *u, int code)
{
    (void)u;
    if (code < 0) return key_last;
    return code < 256 ? key_edge[code] : 0;
}

static void h_textmode(void *u, int on) { (void)u; text_mode = on ? 1 : 0; }

/* SPEC.md 9's config: the author's tuning surface, read by the host because the
 * console never parses JSON. Flat string/number pairs, which is what the format
 * actually holds. The returned pointer is stable until the next call. */
static char cfg_buf[256];

static const char *h_cfg(void *u, const char *key)
{
    const char *text = cart_get("config.json", NULL);
    char pat[80];
    const char *p;
    (void)u;
    if (!text || !key) return NULL;
    snprintf(pat, sizeof pat, "\"%s\"", key);
    p = strstr(text, pat);
    if (!p) return NULL;
    p = strchr(p + strlen(pat), ':');
    if (!p) return NULL;
    p++;
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
    if (*p == '"') {
        const char *e = strchr(++p, '"');
        if (!e || (size_t)(e - p) >= sizeof cfg_buf) return NULL;
        memcpy(cfg_buf, p, (size_t)(e - p));
        cfg_buf[e - p] = 0;
    } else {
        size_t i = 0;
        while (i + 1 < sizeof cfg_buf && *p && *p != ',' && *p != '}' &&
               *p != '\n' && *p != ' ') cfg_buf[i++] = *p++;
        cfg_buf[i] = 0;
    }
    return cfg_buf;
}

/* -- audio out (SPEC.md 8) ------------------------------------------------
 *
 * No lock and no callback thread: the page pulls samples from the same thread
 * that runs the frame, between frames, so the synth is never re-entered
 * mid-verb. That is the browser being easier than SDL, not a shortcut.
 *
 * A compiled cart's `snd` queues its frames in `pcm`, and each pull adds them
 * after the synth at the stream's own rate. */

static int16_t pcm16[AUDIO_MAX];
static float   pcmf[AUDIO_MAX];
static int     audio_on = 0;
/* Has this cart ever asked for a sound? A browser will not start an
 * AudioContext without a gesture, and the page says so in its status line --
 * but a silent cart must not be nagged to tap for audio it never wanted. */
static int     audio_used = 0;
static moy_stream pcm;
static int16_t    pcm_ring[WEB_CART_SND_DEPTH];
static uint32_t   pcm_counts[3];

static uint32_t h_snd(void *u, const uint8_t *frames, uint32_t n)
{
    uint32_t r;
    (void)u;
    if (!n) return moy_stream_room(&pcm);
    r = moy_stream_write(&pcm, frames, n);
    if (r) audio_used = 1;
    return r;
}

static void h_sfx(void *u, int n, int chan, int o, int l) { (void)u; audio_used = 1; moy_audio_sfx(&audio, n, chan, o, l); }
static void h_beep(void *u, float f, float d) { (void)u; audio_used = 1; moy_audio_beep(&audio, f, d); }
static void h_music(void *u, int t, int loop) { (void)u; audio_used = 1; moy_audio_music(&audio, t, loop); }
static void h_music_stop(void *u) { (void)u; moy_audio_music_stop(&audio); }
static void h_sound_stop(void *u, int c) { (void)u; moy_audio_sound_stop(&audio, c); }
static void h_volume(void *u, int l) { (void)u; moy_audio_volume(&audio, l); }

KEEP int moy_web_audio_wanted(void) { return audio_used; }

/* Render n frames and hand back float32, which is what an AudioWorklet takes.
 * Converting here rather than in JS keeps the per-sample loop in wasm and the
 * page's job a single typed-array copy. */
KEEP float *moy_web_audio(int n)
{
    int i;
    if (!audio_on || n <= 0) return NULL;
    if (n > AUDIO_MAX) n = AUDIO_MAX;
    moy_audio_render(&audio, pcm16, n);
    moy_stream_mix(&pcm, pcm16, n, AUDIO_RATE, audio.master);
    for (i = 0; i < n; i++) pcmf[i] = (float)pcm16[i] / 32768.0f;
    return pcmf;
}

/* n frames of output time with nowhere to play them -- an AudioContext the
 * browser has not let start: the cart's stream drains as it would have, so
 * the cart meets the backpressure a silent console gives it. */
KEEP void moy_web_audio_skip(int n)
{
    if (n <= 0) return;
    if (n > AUDIO_MAX) n = AUDIO_MAX;
    memset(pcm16, 0, (size_t)n * sizeof pcm16[0]);
    moy_stream_mix(&pcm, pcm16, n, AUDIO_RATE, 0);
}

/* The stream's counters: frames queued, frames played, output frames that
 * found none. */
KEEP const uint32_t *moy_web_snd_counts(void)
{
    pcm_counts[0] = pcm.in;
    pcm_counts[1] = pcm.out;
    pcm_counts[2] = pcm.starved;
    return pcm_counts;
}

KEEP int moy_web_audio_rate(void) { return AUDIO_RATE; }

/* -- lifecycle ------------------------------------------------------------ */

KEEP void moy_web_reset(void)
{
    if (L) { lua_close(L); L = NULL; }
    listed_free();
    web_cart_close();
    binding = NULL;
    is_wasm = 0;
    files_clear();
    running = 0;
    errmsg[0] = 0;
    memset(held, 0, sizeof held);
    memset(prev, 0, sizeof prev);
    memset(key_down, 0, sizeof key_down);
    memset(key_edge, 0, sizeof key_edge);
    key_last = 0;
    audio_used = 0;
    moy_stream_init(&pcm, pcm_ring, WEB_CART_SND_DEPTH, WEB_CART_SND_RATE);
    touch_reset();
    text_mode = 0;
    now_ms = 0;
}

KEEP const char *moy_web_error(void) { return errmsg; }
KEEP const char *moy_web_title(void) { return title; }
KEEP int moy_web_width(void)  { return cw; }
KEEP int moy_web_height(void) { return ch; }
KEEP int moy_web_fps(void)    { return fps; }
KEEP int moy_web_running(void) { return running; }
KEEP int moy_web_textmode(void) { return text_mode; }
/* SPEC.md 6 layers. malloc/free is all a browser needs: the cart's layers
 * die with its lua_State, and the page has no say in the matter. */
static moy_pixel *h_layer_new(void *u, int w, int h)
{
    (void)u;
    return (moy_pixel *)calloc((size_t)w * (size_t)h, sizeof(moy_pixel));
}

static void h_layer_free(void *u, moy_pixel *pix) { (void)u; free(pix); }

KEEP uint32_t *moy_web_pixels(void) { return rgba; }

/* The framebuffer as SPEC.md 1 indices, which is what a golden frame is. The
 * page never wants this -- it wants the RGBA above -- but conform.mjs writes
 * exactly these bytes, so the browser player is checked by the same suite as
 * every other implementation rather than by a rendering of it. */
KEEP uint8_t *moy_web_indices(void) { return frame; }
/* SPEC.md 9's 256 slots, exposed as memory rather than as verbs: the page loads
 * them from localStorage before boot and writes them back when moy_web_pmem_moved
 * says something changed. Reading 1 KB back and re-encoding it every frame would
 * be a real cost for a value that usually has not moved. */
KEEP int32_t *moy_web_pmem(void) { return pmem_slots; }
KEEP int moy_web_pmem_moved(void) { return pmem_dirty; }
KEEP void moy_web_pmem_clean(void) { pmem_dirty = 0; }

/* Start the cart. Returns 0 on success; on failure the message is in
 * moy_web_error() and the page shows it -- SPEC.md 4.3 wants it reported with
 * the script line number, never swallowed, and a browser console is not a
 * report. */
KEEP int moy_web_boot(uint32_t seed)
{
    const char *manifest = cart_get("manifest.json", NULL);
    const char *source;
    const char *sounds = cart_get("sounds.json", NULL);
    char mainfile[MOY_NAME_MAX] = "main.lua";
    char canvas_s[32] = "320x240", runtime_s[32] = "lua", format_s[16] = "";
    char srcname[MOY_SOURCES_MAX][MOY_NAME_MAX];
    char chunk[MOY_NAME_MAX + 2];
    long srclen = 0;
    int nsrc, i;

    errmsg[0] = 0;
    moy_manifest_str(manifest, "format", format_s, sizeof format_s);
    /* SPEC.md 13: a cart above this player's format level is a newer
     * console's, refused before any of it runs. */
    if (moy_format_level(format_s) > MOY_FORMAT_LEVEL) {
        snprintf(errmsg, sizeof errmsg,
                 "this cart needs a newer console: it is \"%s\", this player "
                 "runs \"moy-%d\" (SPEC.md 13)", format_s, MOY_FORMAT_LEVEL);
        return 1;
    }
    /* SPEC.md 7.3: a cart that needs more touches at once than this page
     * reads is refused before any of it runs, as a runtime it lacks is. */
    if (moy_manifest_needs_touch(manifest) > page_touches) {
        snprintf(errmsg, sizeof errmsg,
                 "this cart needs a multi-touch screen: it is played with %ld "
                 "fingers on the screen at once, and this page reads %d "
                 "(SPEC.md 7.3)", moy_manifest_needs_touch(manifest), page_touches);
        return 1;
    }
    moy_manifest_str(manifest, "runtime", runtime_s, sizeof runtime_s);
    is_wasm = !strcmp(runtime_s, "wasm");
    if (strcmp(runtime_s, "lua") != 0 && !is_wasm) {
        /* SPEC.md 3.1/10: a host refuses what it cannot run rather than
         * guessing. */
        snprintf(errmsg, sizeof errmsg,
                 "this cart declares runtime \"%s\"; this player runs lua and "
                 "wasm (SPEC.md 3.1)", runtime_s);
        return 1;
    }
    if (is_wasm) snprintf(mainfile, sizeof mainfile, "main.wasm");
    moy_manifest_str(manifest, "main", mainfile, sizeof mainfile);
    moy_manifest_str(manifest, "title", title, sizeof title);
    moy_manifest_str(manifest, "canvas", canvas_s, sizeof canvas_s);
    /* SPEC.md 4: the whole load order, refused rather than ignored -- a cart
     * run without its prologue fails inside the author's own code. A compiled
     * cart is one module, and a manifest that lists `sources` for it is
     * refused the same way (SPEC.md 16.1). */
    cart_pal_ok = moy_manifest_palette(manifest, cart_pal);
    nsrc = moy_manifest_sources(manifest, mainfile, srcname, MOY_SOURCES_MAX);
    if (is_wasm && manifest && strstr(manifest, "\"sources\"")) nsrc = -1;
    if (nsrc < 0) {
        snprintf(errmsg, sizeof errmsg,
                 "this cart's \"sources\" is not a load order this player can "
                 "follow (SPEC.md 4)");
        return 1;
    }
    if (manifest) {
        const char *p = strstr(manifest, "\"fps\"");
        fps = 30;
        if (p && (p = strchr(p, ':')) != NULL) fps = atoi(p + 1);
        if (fps != 60) fps = 30;             /* SPEC.md 5: 30 or 60, else 30 */
    }

    /* SPEC.md 3.1: three canvas sizes, a closed set. Running a cart at a size
     * it did not ask for breaks every coordinate in it, so this refuses. */
    if (sscanf(canvas_s, "%dx%d", &cw, &ch) != 2 ||
        !((cw == 320 && ch == 240) || (cw == 160 && ch == 120) ||
          (cw == 128 && ch == 128))) {
        snprintf(errmsg, sizeof errmsg,
                 "this player has no \"%s\" canvas (SPEC.md 3.1)", canvas_s);
        return 1;
    }

    memset(frame, 0, sizeof frame);
    moy_canvas_init(&canvas, frame, cw, ch);
    moy_sheet_init(&sheet, sheet_pix);
    load_sheet();
    load_map();
    load_flags();

    if (moy_bank_parse(&bank, sounds))
        /* A malformed bank means silence, not a dead cart (SPEC.md 8.3), but it
         * is worth saying so -- "my music does not play" is otherwise
         * undebuggable. */
        snprintf(errmsg, sizeof errmsg, "sounds.json is malformed; playing silent");
    load_clips();

    moy_console_init(&con, &canvas, &sheet, &map);
    con.flags = flag_bytes;
    con.host.btn = h_btn;
    con.host.btnp = h_btnp;
    con.host.players = h_players;
    con.host.time_ms = h_time;
    con.host.pmem_get = h_pmem_get;
    con.host.pmem_set = h_pmem_set;
    con.host.quit = h_quit;
    /* Layers: an allocator, because it is entirely libmoy-side -- a buffer and
     * a window copy, with nothing for the page to do differently, and a browser
     * is not short of the 75 KB SPEC.md 1.1 reserves.
     *
     * No `view` callback, and that is a presentation choice rather than a
     * missing capability: this port hands the page a whole-canvas RGBA buffer,
     * so the declared region arrives unscaled -- exactly the degrade SPEC.md 6
     * describes for a console that presents pixel-for-pixel. The cart's call
     * still works and the declaration is still recorded in moy_console, so a
     * page that grows a compositor can read it without a change here. */
    con.host.layer_new = h_layer_new;
    con.host.layer_free = h_layer_free;
    con.host.touch = h_touch;
    con.host.key = h_key;
    con.host.keyp = h_keyp;
    con.host.textmode = h_textmode;
    con.host.cfg = h_cfg;
    moy_srand(&con, seed);

    moy_audio_init(&audio, &bank, AUDIO_RATE);
    audio_on = 1;
    con.host.sfx = h_sfx;
    con.host.beep = h_beep;
    con.host.music = h_music;
    con.host.music_stop = h_music_stop;
    con.host.sound_stop = h_sound_stop;
    con.host.volume = h_volume;

    if (is_wasm) {
        /* Checked and bound here; instantiated and run by the page, which
         * then calls _init (page/cart.js). */
        web_cart_config cfg;
        long len = 0;
        const char *module = cart_get(mainfile, &len);
        if (!module) {
            snprintf(errmsg, sizeof errmsg, "cannot read %s", mainfile);
            return 1;
        }
        memset(&cfg, 0, sizeof cfg);
        cfg.module = (const uint8_t *)module;
        cfg.size = (size_t)len;
        cfg.pages = (uint32_t)moy_manifest_uint(manifest, "memory", 0);
        cfg.w = cw;
        cfg.h = ch;
        cfg.palette = cart_pal_ok ? cart_pal : NULL;
        cfg.sheet = sheet_pix;
        cfg.cells = map.cells;
        cfg.map_w = map.w;
        cfg.map_h = map.h;
        cfg.flags = flag_bytes;
        cfg.host = &con.host;
        cfg.read = h_read;
        cfg.snd = h_snd;
        if (moy_manifest_writable(manifest, writable, sizeof writable) < 0) writable[0] = 0;
        cfg.writable = writable;
        cfg.written = h_written;
        cfg.write = h_write;
        cfg.erase = h_erase;
        cfg.list = h_list;
        moy_stream_init(&pcm, pcm_ring, WEB_CART_SND_DEPTH, WEB_CART_SND_RATE);
        cfg.seed = seed;
        cfg.limit = WASM_LIMIT;
        binding = web_cart_open(&cfg, errmsg, sizeof errmsg);
        if (!binding) return 1;
        snprintf(module_name, sizeof module_name, "%s", mainfile);
        running = 1;
        return 0;
    }

    if (moy_manifest_writable(manifest, writable, sizeof writable) < 0) writable[0] = 0;
    con.host.read = h_read;
    con.host.writable = writable;
    con.host.written = h_written;
    con.host.write = h_write;
    con.host.erase = h_erase;
    con.host.list = h_list;
    L = luaL_newstate();
    if (!L) { snprintf(errmsg, sizeof errmsg, "no lua_State"); return 1; }
    moy_lua_open(L, &con);
    moy_p8_open(L, &con, &p8, p8_mem, p8_rom);   /* the PICO-8 machine, for ports */

    /* Each script its own chunk, in the manifest's order (SPEC.md 4). The
     * chunk name is "@file" so 4.3's line number arrives naming the file it
     * counts from -- `p8.lua:412` rather than a line in a program nobody
     * wrote. */
    for (i = 0; i < nsrc; i++) {
        source = cart_get(srcname[i], &srclen);
        if (!source) {
            snprintf(errmsg, sizeof errmsg, "cannot read %s", srcname[i]);
            lua_close(L);
            L = NULL;
            return 1;
        }
        snprintf(chunk, sizeof chunk, "@%.*s", MOY_NAME_MAX - 1, srcname[i]);
        if (luaL_loadbuffer(L, source, (size_t)srclen, chunk) != LUA_OK ||
            lua_pcall(L, 0, 0, 0) != LUA_OK) {
            snprintf(errmsg, sizeof errmsg, "%s", lua_tostring(L, -1));
            lua_close(L);
            L = NULL;
            return 1;
        }
    }
    if (moy_lua_init(L, errmsg, sizeof errmsg)) { lua_close(L); L = NULL; return 1; }
    running = 1;
    return 0;
}

/* -- input ---------------------------------------------------------------- */

KEEP void moy_web_button(int b, int down)
{
    if (b >= 0 && b < MOY_BTN_COUNT) held[b] = down ? 1 : 0;
}

/* A pointer on the canvas, by its pointerId: down (or moved while down) at
 * x, y in canvas coordinates, or lifted there. One that lifts before a tick
 * has dealt it is a tap, kept for the next tick. */
KEEP void moy_web_contact(int id, int x, int y, int down)
{
    int i;
    for (i = 0; i < n_down && down_c[i].id != id; i++) {}
    if (down) {
        if (i == n_down) {
            if (n_down == WEB_CONTACTS) return;
            down_seen[n_down++] = 0;
        }
        down_c[i] = (web_contact){id, x, y};
        return;
    }
    if (i == n_down) return;
    if (!down_seen[i] && n_taps < WEB_CONTACTS) taps_c[n_taps++] = (web_contact){id, x, y};
    for (; i + 1 < n_down; i++) { down_c[i] = down_c[i + 1]; down_seen[i] = down_seen[i + 1]; }
    n_down--;
}

/* The idle mouse: touch(0)'s place while nothing presses. */
KEEP void moy_web_hover(int x, int y)
{
    if (ptr_bound || ptr_tap || ptr_held) return;
    ptr_x = x;
    ptr_y = y;
}

/* How many touches at once this page reads (its navigator.maxTouchPoints, 1
 * for a mouse alone), which a cart's `needs` is held to at boot. */
KEEP void moy_web_touches(int n) { page_touches = n < 1 ? 1 : n > WEB_SLOTS ? WEB_SLOTS : n; }

KEEP void moy_web_key(int code, int down)
{
    if (code < 0 || code >= 256) return;
    if (down && !key_down[code]) key_edge[code] = 1;
    key_down[code] = down ? 1 : 0;
    if (down) key_last = code;
}

/* -- the frame ------------------------------------------------------------ */

/* The btnp and key edges are latched for exactly one tick, and cleared
 * AFTER the cart has seen them -- clearing on the way in would race a press
 * that arrived between frames and drop it entirely. The touch edges are
 * touch_tick's, which keeps a tap that pressed and lifted between frames. */
static void latch(void)
{
    int i;
    for (i = 0; i < MOY_BTN_COUNT; i++) prev[i] = held[i];
    memset(key_edge, 0, sizeof key_edge);
}

/* One tick: input edges, update, draw, colour. Returns 0 while the cart is
 * running, 1 if it errored (moy_web_error has the message), 2 if it quit. */
KEEP int moy_web_frame(float dt, double t_ms)
{
    const uint8_t *pal = cart_pal_ok ? cart_pal : moy_palette_default;
    int i, n = cw * ch;

    if (!running || !L) return running ? 1 : 2;
    now_ms = t_ms;
    /* SPEC.md 5: dt is real elapsed time, so speed * dt is right at any rate.
     * Clamped so a backgrounded tab does not teleport everything on return. */
    if (dt > 0.25f) dt = 0.25f;
    if (dt < 0.0f) dt = 0.0f;

    touch_tick();
    moy_reset_state(&canvas);                /* draw state is per-frame (6) */
    if (moy_lua_update(L, dt, errmsg, sizeof errmsg)) { running = 0; return 1; }
    if (moy_lua_draw(L, errmsg, sizeof errmsg))       { running = 0; return 1; }

    latch();

    /* pixels out: the one place the console's colours become anyone else's.
     * The canvas already holds the frame as shown (SPEC.md 6: both palettes
     * compose at draw time). Little-endian RGBA, which is what an ImageData
     * wants byte for byte. */
    for (i = 0; i < n; i++) {
        const uint8_t *e = pal + (size_t)frame[i] * 3;
        rgba[i] = 0xFF000000u | ((uint32_t)e[2] << 16) | ((uint32_t)e[1] << 8) | e[0];
    }
    if (!running) return 2;
    return 0;
}

/* -- a compiled cart's frame ----------------------------------------------
 *
 * The page calls the hooks between these two (page/cart.js): tick, then
 * _update and _draw through the binding, then present -- only when _draw
 * finished, since a frame a trap interrupted is never shown. */

KEEP int moy_web_runtime(void) { return is_wasm; }
KEEP void *moy_web_binding(void) { return binding; }

/* The compiled cart's module, as the page handed it over. */
KEEP const char *moy_web_module(long *len)
{
    return cart_get(module_name, len);
}

KEEP void moy_web_wasm_tick(double t_ms)
{
    now_ms = t_ms;
    touch_tick();
    web_cart_reset_state();                   /* draw state is per-frame (6) */
}

/* RGB565 widened to the page's RGBA by repeating each channel's high bits;
 * then the tick's input edges are spent. */
KEEP void moy_web_wasm_present(void)
{
    const uint16_t *px = web_cart_frame();
    int i, n = cw * ch;
    if (px)
        for (i = 0; i < n; i++) {
            uint32_t v = px[i], r = v >> 11, g = (v >> 5) & 63u, b = v & 31u;
            rgba[i] = 0xFF000000u | (((b << 3) | (b >> 2)) << 16)
                    | (((g << 2) | (g >> 4)) << 8) | ((r << 3) | (r >> 2));
        }
    latch();
}

/* The compiled cart's screen as RGB565 words, which is what its golden is. */
KEEP const uint16_t *moy_web_wasm_frame(void) { return web_cart_frame(); }

/* Emscripten wants an entry point; the loop belongs to the page. */
int main(void) { return 0; }
