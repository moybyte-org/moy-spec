/* moy_bitmap_sspr against its formula, swept. The reference is the stretch
 * moy_sspr draws, written per destination pixel through moy_pix -- which owns
 * camera, clip and the store -- with the bitmap's own rules: a sample past
 * the bitmap or an index past the palette draws nothing, the colorkey and palt
 * are transparent. The kernel's whole-number path resolves blocks and walks
 * clipped runs instead, so the risk is every edge: a region hanging past each
 * side of the bitmap, a rect past each side of the clip, flips, camera, and
 * the stretches that are and are not whole multiples. Any differing pixel
 * fails. Built twice by the Makefile, once per pixel type. */
#include <stdio.h>
#include <string.h>

#include "moy.h"

#define W 96
#define H 72
#define BW 13
#define BH 11

static moy_pixel bufA[W * H];
static moy_pixel bufB[W * H];
static uint8_t bpix[BW * BH];

static void reference(moy_canvas *c, const moy_bitmap *b, int sx, int sy, int sw, int sh,
                      int dx, int dy, int dw, int dh, int colorkey, int flip)
{
    int i, j, fx = flip & 1, fy = (flip >> 1) & 1;
    if (sw <= 0 || sh <= 0 || dw <= 0 || dh <= 0) return;
    for (j = 0; j < dh; j++) {
        int v = (j * sh) / dh, ry;
        if (fy) v = sh - 1 - v;
        ry = sy + v;
        for (i = 0; i < dw; i++) {
            int u = (i * sw) / dw, rx, p;
            if (fx) u = sw - 1 - u;
            rx = sx + u;
            if (rx < 0 || rx >= b->w || ry < 0 || ry >= b->h) continue;
            p = b->pix[ry * b->w + rx];
            if (p >= MOY_PALETTE || p == colorkey || c->palt[p]) continue;
            moy_pix(c, dx + i, dy + j, p);
        }
    }
}

static void setup(moy_canvas *c, moy_pixel *buf, int cam, int clipped, int state)
{
    memset(buf, 0x5a, sizeof(bufA));
    moy_canvas_init(c, buf, W, H);
    if (cam) moy_camera(c, -7, 5);
    if (clipped) moy_clip(c, 9, 6, 61, 47);
    if (state) {
        moy_palt(c, 3, 1);
        moy_pal(c, 5, 40);
        moy_pal_screen(c, 40, 12);
    }
}

int main(void)
{
    static const int regions[][4] = {
        {0, 0, BW, BH}, {2, 3, 5, 4}, {-3, -2, 8, 7}, {9, 8, 7, 6},
        {-20, 0, 6, 5}, {0, 0, 1, 1}, {4, -1, 3, 14},
    };
    static const int stretch[][2] = {
        {1, 1}, {2, 2}, {3, 3}, {2, 3}, {1, 4},     /* whole multiples */
        {0, 0}, {-1, 2}, {5, 0},                    /* +k pixels: the formula path */
    };
    static const int places[][2] = {
        {20, 15}, {-6, -4}, {80, 60}, {3, 40}, {50, -9},
    };
    static const int keys[] = {-1, 0, 7, 70};
    int n = 0, bad = 0, i;
    size_t r, s, p, k;
    int cam, clipped, state, flip;
    for (i = 0; i < BW * BH; i++)                   /* 0..77: some past the palette */
        bpix[i] = (uint8_t)((i * 37 + i / 5) % 78);
    for (r = 0; r < sizeof regions / sizeof regions[0]; r++)
    for (s = 0; s < sizeof stretch / sizeof stretch[0]; s++)
    for (p = 0; p < sizeof places / sizeof places[0]; p++)
    for (k = 0; k < sizeof keys / sizeof keys[0]; k++)
    for (flip = 0; flip < 4; flip++)
    for (cam = 0; cam < 2; cam++)
    for (clipped = 0; clipped < 2; clipped++)
    for (state = 0; state < 2; state++) {
        moy_canvas ca, cb;
        moy_bitmap b;
        int sw = regions[r][2], sh = regions[r][3], dw, dh;
        if (stretch[s][0] > 0 && stretch[s][1] > 0 && s < 5) {
            dw = sw * stretch[s][0];
            dh = sh * stretch[s][1];
        } else {
            dw = sw * 2 + stretch[s][0] + 1;
            dh = sh + stretch[s][1] + 1;
        }
        b.pix = bpix; b.w = BW; b.h = BH;
        setup(&ca, bufA, cam, clipped, state);
        setup(&cb, bufB, cam, clipped, state);
        moy_bitmap_sspr(&ca, &b, regions[r][0], regions[r][1], sw, sh,
                        places[p][0], places[p][1], dw, dh, keys[k], flip);
        reference(&cb, &b, regions[r][0], regions[r][1], sw, sh,
                  places[p][0], places[p][1], dw, dh, keys[k], flip);
        n++;
        if (memcmp(bufA, bufB, sizeof bufA) != 0) {
            if (bad < 5)
                fprintf(stderr, "differs: region %zu stretch %zu place %zu key %d "
                        "flip %d cam %d clip %d state %d\n", r, s, p, keys[k], flip,
                        cam, clipped, state);
            bad++;
        }
    }
    {
        /* Nothing, and no read, for an empty region, rect or bitmap. */
        moy_canvas c;
        moy_bitmap none = {NULL, 4, 4};
        moy_bitmap b = {bpix, BW, BH};
        setup(&c, bufA, 0, 0, 0);
        memcpy(bufB, bufA, sizeof bufA);
        moy_bitmap_sspr(&c, &none, 0, 0, 4, 4, 0, 0, 4, 4, -1, 0);
        moy_bitmap_sspr(&c, &b, 0, 0, 0, 4, 0, 0, 4, 4, -1, 0);
        moy_bitmap_sspr(&c, &b, 0, 0, 4, 4, 0, 0, 4, -1, -1, 0);
        moy_bitmap_sspr(&c, &b, 0, 0, 4, 4, 2000000000, 2000000000, 2000000000, 4, -1, 0);
        moy_bitmap_sspr(&c, &b, 2000000000, 0, 4, 4, -2000000000, 0, 2000000000, 4, -1, 0);
        n++;
        if (memcmp(bufA, bufB, sizeof bufA) != 0) {
            fprintf(stderr, "an empty or far-off draw wrote pixels\n");
            bad++;
        }
    }
    printf("bitmap_sspr: %d cases, %d differ\n", n, bad);
    return bad != 0;
}
