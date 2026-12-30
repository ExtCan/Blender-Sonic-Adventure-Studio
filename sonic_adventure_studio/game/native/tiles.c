/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * The lists of polygons a game sends the video chip, kept as it writes them
 * and turned into triangles with what each is drawn with. Also PRS, the
 * packing the game's files use, which is quicker here than on the CPU. */
#include <string.h>

#include "console.h"

struct corner {
    float x, y, z, u, v; /* on the screen, with z one over the distance */
    u8 color[4], offset[4]; /* red, green, blue, alpha. offset is added */
};

struct batch {
    u32 list, control, depth, blend, texture; /* the header's words */
    u32 mark, order;
    u32 first, count; /* corners, three to a triangle */
};

void tiles_send(struct tiles *t, u32 at, const u32 *words)
{
    u32 slot = at / 32;
    if (slot >= LISTS * LIST_SLOTS) {
        return;
    }
    memcpy(t->words[slot], words, 32);
    t->order[slot] = t->sent++;
    t->marks[slot] = t->mark;
    at = at % LIST_SIZE + 32;
    if (at > t->end[slot / LIST_SLOTS]) {
        t->end[slot / LIST_SLOTS] = at;
    }
}

API void tiles_clear(struct tiles *t)
{
    memset(t->end, 0, sizeof(t->end));
    t->sent = 0;
    t->mark = 0;
}

static void packed(u8 *to, u32 argb)
{
    to[0] = (u8)(argb >> 16);
    to[1] = (u8)(argb >> 8);
    to[2] = (u8)argb;
    to[3] = (u8)(argb >> 24);
}

static u8 whole(float v)
{
    return v <= 0.0f ? 0 : v >= 1.0f ? 255 : (u8)(v * 255.0f + 0.5f);
}

static float number(u32 word)
{
    float f;
    memcpy(&f, &word, 4);
    return f;
}

static void floating(u8 *to, const u32 *argb)
{
    to[0] = whole(number(argb[1]));
    to[1] = whole(number(argb[2]));
    to[2] = whole(number(argb[3]));
    to[3] = whole(number(argb[0]));
}

static void scaled(u8 *to, const u8 *face, u32 word)
{
    float by = number(word);
    int i;
    by = by < 0.0f ? 0.0f : by > 1.0f ? 1.0f : by;
    for (i = 0; i < 3; i++) {
        to[i] = (u8)(face[i] * by + 0.5f);
    }
    to[3] = face[3];
}

static void texel(struct corner *c, const u32 *words, int half)
{
    if (half) {
        c->u = number(words[0] & 0xffff0000u);
        c->v = number(words[0] << 16);
    } else {
        c->u = number(words[0]);
        c->v = number(words[1]);
    }
}

/* turn the lists into triangles. returns how many batches, and how many
 * corners in *corners */
API u32 tiles_build(const struct tiles *t, struct corner *out, u32 out_most,
                    struct batch *batches, u32 batch_most, u32 *corners)
{
    static const u32 shown[] = {0, 4, 2};
    u32 made = 0, used = 0, which;

    for (which = 0; which < 3; which++) {
        u32 list = shown[which], at = 0, count = t->end[list] / 32;
        const u32(*slots)[8] = &t->words[list * LIST_SLOTS];
        const u32 *orders = &t->order[list * LIST_SLOTS];
        const u32 *marks = &t->marks[list * LIST_SLOTS];
        struct batch *b = NULL;
        struct corner strip[3];
        u8 face[4] = {255, 255, 255, 255}, face_offset[4] = {0, 0, 0, 0};
        u32 strip_count = 0, control = 0;
        u32 sprite_color = 0, sprite_offset = 0;

        while (at < count) {
            const u32 *w = slots[at];
            u32 type = w[0] >> 29, color, i;

            if (type == 4 || type == 5) {
                if (made == batch_most) {
                    *corners = used;
                    return made;
                }
                control = w[0];
                b = &batches[made++];
                b->list = list;
                b->control = control;
                b->depth = w[1];
                b->blend = w[2];
                b->texture = control & 8 ? w[3] : 0;
                b->mark = marks[at];
                b->order = orders[at];
                b->first = used;
                b->count = 0;
                strip_count = 0;
                color = (control >> 4) & 3;
                if (type == 5) {
                    sprite_color = w[4];
                    sprite_offset = w[5];
                } else if (color == 2) {
                    if (control & 0x40 || (control & 0xc) == 0xc) {
                        at++; /* a header of 64 bytes holds them in its second half */
                        if (at < count) {
                            floating(face, slots[at]);
                            floating(face_offset, slots[at] + 4);
                        }
                    } else {
                        floating(face, w + 4);
                        memset(face_offset, 0, 4);
                    }
                }
                at++;
                continue;
            }
            if (type != 7 || b == NULL) {
                at++; /* a list's end, a clip or an unused slot */
                continue;
            }
            if ((b->control >> 29) == 5) { /* a sprite: four corners at once */
                u32 all[16];
                struct corner c[4];
                float d[3][3], uv[3][2], det, s, r;

                memcpy(all, w, 32);
                memset(all + 8, 0, 32);
                if (at + 1 < count) {
                    memcpy(all + 8, slots[at + 1], 32);
                }
                at += 2;
                memset(c, 0, sizeof(c));
                memset(uv, 0, sizeof(uv));
                for (i = 0; i < 3; i++) {
                    d[i][0] = c[i].x = number(all[1 + i * 3]);
                    d[i][1] = c[i].y = number(all[2 + i * 3]);
                    d[i][2] = c[i].z = number(all[3 + i * 3]);
                    if (control & 8) {
                        texel(&c[i], &all[13 + i], 1);
                        uv[i][0] = c[i].u;
                        uv[i][1] = c[i].v;
                    }
                }
                c[3].x = number(all[10]);
                c[3].y = number(all[11]);
                /* the fourth lies in the others' plane */
                det = (d[0][0] - d[1][0]) * (d[2][1] - d[1][1]) -
                      (d[2][0] - d[1][0]) * (d[0][1] - d[1][1]);
                if (det != 0.0f) {
                    s = ((c[3].x - d[1][0]) * (d[2][1] - d[1][1]) -
                         (d[2][0] - d[1][0]) * (c[3].y - d[1][1])) / det;
                    r = ((d[0][0] - d[1][0]) * (c[3].y - d[1][1]) -
                         (c[3].x - d[1][0]) * (d[0][1] - d[1][1])) / det;
                } else {
                    s = r = 1.0f;
                }
                c[3].z = d[1][2] + s * (d[0][2] - d[1][2]) + r * (d[2][2] - d[1][2]);
                c[3].u = uv[1][0] + s * (uv[0][0] - uv[1][0]) + r * (uv[2][0] - uv[1][0]);
                c[3].v = uv[1][1] + s * (uv[0][1] - uv[1][1]) + r * (uv[2][1] - uv[1][1]);
                for (i = 0; i < 4; i++) {
                    packed(c[i].color, sprite_color);
                    if (control & 4) {
                        packed(c[i].offset, sprite_offset);
                    }
                }
                if (used + 6 > out_most) {
                    *corners = used;
                    return made;
                }
                out[used] = c[0];
                out[used + 1] = c[1];
                out[used + 2] = c[2];
                out[used + 3] = c[0];
                out[used + 4] = c[2];
                out[used + 5] = c[3];
                used += 6;
                b->count += 6;
                continue;
            } else {
                struct corner c;
                u32 textured = control & 8, offset = control & 4;

                color = (control >> 4) & 3;
                memset(&c, 0, sizeof(c));
                c.x = number(w[1]);
                c.y = number(w[2]);
                c.z = number(w[3]);
                if (textured) {
                    texel(&c, w + 4, control & 1);
                }
                if (color == 0) {
                    packed(c.color, w[6]);
                    if (textured && offset) {
                        packed(c.offset, w[7]);
                    }
                } else if (color == 1) {
                    if (textured) {
                        at++;
                        if (at < count) {
                            floating(c.color, slots[at]);
                            if (offset) {
                                floating(c.offset, slots[at] + 4);
                            }
                        }
                    } else {
                        floating(c.color, w + 4);
                    }
                } else {
                    scaled(c.color, face, w[6]);
                    if (textured && offset) {
                        scaled(c.offset, face_offset, w[7]);
                    }
                }
                at++;
                if (strip_count >= 2) {
                    if (used + 3 > out_most) {
                        *corners = used;
                        return made;
                    }
                    /* every other triangle of a strip turns the other way */
                    out[used] = strip[strip_count & 1 ? 1 : 0];
                    out[used + 1] = strip[strip_count & 1 ? 0 : 1];
                    out[used + 2] = c;
                    used += 3;
                    b->count += 3;
                    strip[0] = strip[1];
                    strip[1] = c;
                } else {
                    strip[strip_count] = c;
                }
                strip_count++;
                if (w[0] & 0x10000000u) {
                    strip_count = 0;
                }
            }
        }
    }
    *corners = used;
    return made;
}

/* unpack a PRS stream. returns its size, or 0 if it is broken or won't fit */
API u32 prs_unpack(const u8 *src, u32 size, u8 *out, u32 most)
{
    u32 at = 0, to = 0, control = 0, bits = 0;

#define BIT(name)                                                             \
    if (bits == 0) {                                                          \
        if (at >= size) {                                                     \
            return 0;                                                         \
        }                                                                     \
        control = src[at++];                                                  \
        bits = 8;                                                             \
    }                                                                         \
    name = control & 1;                                                       \
    control >>= 1;                                                            \
    bits--
    for (;;) {
        u32 b, high, low, length, back;

        BIT(b);
        if (b) {
            if (at >= size || to >= most) {
                return 0;
            }
            out[to++] = src[at++];
            continue;
        }
        BIT(b);
        if (b) {
            u32 word;
            if (at + 2 > size) {
                return 0;
            }
            word = src[at] | src[at + 1] << 8;
            at += 2;
            if (word == 0) {
                return to;
            }
            back = 0x2000 - (word >> 3);
            length = word & 7;
            if (length == 0) {
                if (at >= size) {
                    return 0;
                }
                length = src[at++] + 1u;
            } else {
                length += 2;
            }
        } else {
            BIT(high);
            BIT(low);
            length = (high << 1 | low) + 2;
            if (at >= size) {
                return 0;
            }
            back = 0x100 - src[at++];
        }
        if (back > to || length > most - to) {
            return 0;
        }
        while (length--) {
            out[to] = out[to - back];
            to++;
        }
    }
#undef BIT
}
