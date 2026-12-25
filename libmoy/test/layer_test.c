/* A layer's life, against a cart that ends it at the wrong moment: built with
 * the address sanitizer over a host that mallocs each layer's pixels and frees
 * them, as the desktop and the browser players do, so one byte drawn into a
 * layer that is gone stops the test.
 *
 *   make layer-test
 */

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lua.h"
#include "lauxlib.h"

#include "moy.h"

static int live, fails;

static moy_pixel *h_layer_new(void *u, int w, int h)
{
    (void)u;
    live++;
    return (moy_pixel *)calloc((size_t)w * (size_t)h, sizeof(moy_pixel));
}

static void h_layer_free(void *u, moy_pixel *pix)
{
    (void)u;
    live--;
    free(pix);
}

/* `src` in a console of its own. It answers true from GOT for a pass, and
 * leaves the verbs drawing on the screen and no layer behind it. */
static void cart(const char *what, const char *src)
{
    static moy_pixel fb[32 * 16];
    moy_console con;
    moy_canvas cv;
    lua_State *L = luaL_newstate();
    int good;
    moy_canvas_init(&cv, fb, 32, 16);
    moy_console_init(&con, &cv, NULL, NULL);
    con.host.layer_new = h_layer_new;
    con.host.layer_free = h_layer_free;
    moy_lua_open(L, &con);
    good = luaL_loadstring(L, src) == LUA_OK && lua_pcall(L, 0, 0, 0) == LUA_OK;
    if (!good) printf("  %s\n", lua_tostring(L, -1));
    lua_getglobal(L, "GOT");
    good = good && lua_toboolean(L, -1) && con.canvas == &cv;
    lua_close(L);
    good = good && live == 0;
    printf("  %-4s %s\n", good ? "ok" : "FAIL", what);
    if (!good) fails++;
    live = 0;
}

/* Garbage enough for whole collections. */
#define CHURN "local function churn() local t for i = 1, 20000 do t = { i, {} } end end\n"

static const char *const CARTS[][2] = {
    { "a cart reads no layer's metatable",
      "local lay = make_layer(8, 8)\n"
      "local mt = getmetatable(lay)\n"
      "if mt then mt.__gc(lay) lay:rect(0, 0, 8, 8, 3) end\n"
      "GOT = mt == false\n" },
    { "a layer collected beside the table whose __gc draws on it refuses",
      CHURN
      "local n, bad = 0, 0\n"
      "for i = 1, 50 do\n"
      "  local t = setmetatable({}, { __gc = function(t)\n"
      "    n = n + 1\n"
      "    if pcall(t.lay.rect, t.lay, 0, 0, 8, 8, 3) then bad = bad + 1 end\n"
      "    if pcall(draw_layer, t.lay, 0, 0) then bad = bad + 1 end\n"
      "  end })\n"
      "  t.lay = make_layer(8, 8)\n"
      "end\n"
      "churn()\n"
      "GOT = n > 0 and bad == 0\n" },
    { "a verb that raises gives the screen its verbs back",
      "local lay = make_layer(8, 8)\n"
      "local ok, why = pcall(lay.print, lay, setmetatable({}, { __tostring = function() error('boom', 0) end }))\n"
      "rect(0, 0, 8, 8, 5)\n"
      "GOT = not ok and why == 'boom' and pix(1, 1) == 5 and lay:pix(1, 1) == 0\n" },
    { "a layer dropped while it is drawn on stays until the verb is done",
      CHURN
      "lay = make_layer(8, 8)\n"
      "lay:print(setmetatable({}, { __tostring = function() lay = nil churn() return 'x' end }), 0, 0, 7)\n"
      "GOT = true\n" },
    { "a layer verb takes its arguments and answers as the screen's does",
      "local lay = make_layer(8, 8)\n"
      "lay:camera(2, 1)\n"
      "local x, y = lay:camera()\n"
      "lay:rect(0, 0, 4, 4, 9)\n"
      "GOT = x == 2 and y == 1 and lay:pix(3, 3) == 9 and lay:pix(4, 4) == 0\n" },
};

int main(int argc, char **argv)
{
    size_t i;
    for (i = 0; i < sizeof CARTS / sizeof CARTS[0]; i++)
        if (argc < 2 || (size_t)atoi(argv[1]) == i) cart(CARTS[i][0], CARTS[i][1]);
    printf("%s\n", fails ? "layer-test: FAILED" : "layer-test: ok");
    return fails != 0;
}
