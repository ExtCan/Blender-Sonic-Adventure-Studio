/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * An SH-4, the Dreamcast's CPU, with just enough of the console round it to
 * run a game's own compiled code out of its RAM: main RAM, the operand cache
 * used as RAM, video RAM and the video chip's registers as plain memory, the
 * store queues, the lists they send the video chip (tiles.c) and the sound
 * chip with its own CPU (sound.c). There is no drive or picture. The host
 * replaces the game's calls into the rest with hooks.
 *
 * A hook is an illegal opcode written over a function's first instruction.
 * It returns at once with a value, notes its arguments in a log, or stops
 * sh4_run so that the host can serve the call. Two kinds let the function
 * run: one tells the host first, the other notes which it is for what gets
 * drawn next.
 *
 * It has no code or data of any game in it. */
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <xmmintrin.h>

#include "console.h"

/* a Dreamcast has 16 MB, mirrored through 64. the rest is the host's here, for
 * land bigger than a stage's */
#define RAM_SIZE 0x4000000u
#define VRAM_SIZE 0x800000u
#define PVR_REGS_SIZE 0x10000u
#define OCRAM_SIZE 0x2000u
#define HOOK_OPCODE 0xfffdu
#define HOOKS 4096
#define LOG_SIZE 65536
#define TRACE_SIZE 64

enum { STOP_RETURNED, STOP_HOOK, STOP_STEPS, STOP_ILLEGAL, STOP_BAD_ADDRESS };
enum { HOOK_NONE, HOOK_RETURN, HOOK_LOG, HOOK_HOST, HOOK_END, HOOK_WATCH, HOOK_MARK };

typedef union {
    u32 u[16];
    float f[16];
} bank;

struct hook {
    u32 address;
    u32 kind;
    u32 value;
    u32 tag;
    u32 original;
    u32 count;
};

/* a logged call: its arguments, and XMTRX, where Ninja keeps the current
 * matrix */
struct record {
    u32 tag, pc, pr;
    u32 r[4];
    u32 stack[2];
    float f[4];
    float m[16];
    u32 texlist;
    u32 glass; /* SEE_THROUGH or TINTED: the function runs, for the chip's lists to have it */
};

struct sh4 {
    u32 r[16];
    u32 bank_r[8];
    u32 pc, npc, pr, gbr, vbr, mach, macl, sr, ssr, spc, sgr, dbr;
    u32 fpscr, fpul;
    bank fr[2];
    u32 front; /* which of fr is FR0 to FR15. the other is XF */
    u32 stop, stop_info;
    u64 steps;
    u32 sq[16];
    u32 qacr[2]; /* the areas the store queues go to */
    u32 timers[12]; /* the timers' registers, which hold what they're set to */
    u32 texlist_pointer;
    u32 record_count;
    u32 bad_reads, bad_writes, bad_last, bad_last_pc;
    u32 strict;
    u32 hook_count;
    u32 trace_at;
    u32 trace[TRACE_SIZE];
    struct hook hooks[HOOKS];
    struct record records[LOG_SIZE];
    u8 ocram[OCRAM_SIZE];
    u8 *ram, *vram, *aram, *pvr_regs;
    struct tiles *tiles;
    struct sound *sound;
    u32 resume; /* a watched function the host has been told of */
    u32 glass_mark; /* what marks the triangles of models one can see through. 0 runs none */
    u32 attr_at[3]; /* Ninja's control flags, and what it ands and ors into materials' */
    u32 tint_at; /* the color it adds to materials, or has in their place */
};

#define RN c->r[n]
#define RM c->r[m]
#define T (c->sr & 1u)
#define SET_T(x) (c->sr = (c->sr & ~1u) | ((x) ? 1u : 0u))
#define PR_BIT (c->fpscr & (1u << 19))
#define SZ_BIT (c->fpscr & (1u << 20))
#define FR (c->fr[c->front])
#define XF (c->fr[c->front ^ 1])

static void host_rounding(struct sh4 *c)
{
    /* SH-4: DN flushes denormals, RM 1 rounds to zero */
    u32 csr = 0x1f80;
    if (c->fpscr & (1u << 18)) {
        csr |= 0x8040;
    }
    if ((c->fpscr & 3) == 1) {
        csr |= 0x6000;
    }
    _mm_setcsr(csr);
}

static u8 *address(struct sh4 *c, u32 a, u32 size)
{
    u32 p = a & 0x1fffffffu;
    (void)size;
    if ((a >> 26) == 0x1f) { /* 0x7c000000: the operand cache as RAM */
        /* with OIX clear, bit 13 picks the half */
        return c->ocram + (((a >> 1) & 0x1000u) | (a & 0xfffu));
    }
    if ((p >> 26) == 3) {
        return c->ram + (p & (RAM_SIZE - 1));
    }
    if ((a >> 26) == 0x38) { /* 0xe0000000: the store queues */
        return (u8 *)c->sq + (a & 0x3cu) + (a & 3u);
    }
    if (a - 0xffd80000u < 48) {
        return (u8 *)c->timers + (a - 0xffd80000u);
    }
    if ((a | 4) == 0xff00003cu) {
        return (u8 *)&c->qacr[(a >> 2) & 1];
    }
    if ((p >> 26) == 1) {
        return c->vram + (p & (VRAM_SIZE - 1));
    }
    if ((p & 0x1f800000u) == 0x00800000u) {
        /* the game waits on the sound CPU here, so let it get on */
        sound_poll(c->sound);
        return c->aram + (p & (ARAM_SIZE - 1));
    }
    if ((p >> 16) == 0x5f) {
        return c->pvr_regs + (p & (PVR_REGS_SIZE - 1));
    }
    return NULL;
}

#define IS_SOUND_REG(a) (((a) & 0x1fff0000u) == 0x00700000u)

static u32 bad(struct sh4 *c, u32 a, int write)
{
    if (write) {
        c->bad_writes++;
    } else {
        c->bad_reads++;
    }
    c->bad_last = a;
    c->bad_last_pc = c->pc - 2;
    /* below 0x00800000 is the boot ROM and flash, where a null lands */
    if (c->strict && (a & 0x1fffffffu) < 0x00200000u) {
        c->stop = STOP_BAD_ADDRESS + 1;
        c->stop_info = a;
    }
    return 0;
}

#define IS_RAM(a) ((((a) >> 26) & 7u) == 3u && (a) < 0xe0000000u && ((a) >> 26) != 0x1f)

#define ACCESS(bits)                                                          \
    static __forceinline u##bits read##bits(struct sh4 *c, u32 a)             \
    {                                                                         \
        u8 *p;                                                                \
        if (IS_RAM(a)) {                                                      \
            return *(u##bits *)(c->ram + (a & (RAM_SIZE - 1)));               \
        }                                                                     \
        if (IS_SOUND_REG(a)) {                                                \
            return (u##bits)sound_read(c->sound, a & 0xffffu, bits / 8);      \
        }                                                                     \
        p = address(c, a, bits / 8);                                          \
        return p ? *(u##bits *)p : (u##bits)bad(c, a, 0);                     \
    }                                                                         \
    static __forceinline void write##bits(struct sh4 *c, u32 a, u##bits v)    \
    {                                                                         \
        u8 *p;                                                                \
        if (IS_RAM(a)) {                                                      \
            *(u##bits *)(c->ram + (a & (RAM_SIZE - 1))) = v;                  \
            return;                                                           \
        }                                                                     \
        if (IS_SOUND_REG(a)) {                                                \
            sound_write(c->sound, a & 0xffffu, v, bits / 8);                  \
            return;                                                           \
        }                                                                     \
        p = address(c, a, bits / 8);                                          \
        if (p) {                                                              \
            *(u##bits *)p = v;                                                \
        } else {                                                              \
            bad(c, a, 1);                                                     \
        }                                                                     \
    }
#ifndef _MSC_VER
#define __forceinline inline __attribute__((always_inline))
#endif
ACCESS(8)
ACCESS(16)
ACCESS(32)

static double get_dr(struct sh4 *c, u32 n)
{
    union { u32 u[2]; double d; } v;
    v.u[1] = FR.u[n & ~1u];
    v.u[0] = FR.u[n | 1u];
    return v.d;
}

static void set_dr(struct sh4 *c, u32 n, double d)
{
    union { u32 u[2]; double d; } v;
    v.d = d;
    FR.u[n & ~1u] = v.u[1];
    FR.u[n | 1u] = v.u[0];
}

/* the pair a 64-bit FMOV names: DRn, or XDn for an odd number */
static u32 *pair(struct sh4 *c, u32 n)
{
    return (n & 1) ? &XF.u[n & ~1u] : &FR.u[n];
}

static s32 to_int(double v)
{
    if (v != v) {
        return (s32)0x80000000;
    }
    if (v >= 2147483648.0) {
        return 0x7fffffff;
    }
    if (v < -2147483648.0) {
        return (s32)0x80000000;
    }
    return (s32)v;
}

static void set_sr(struct sh4 *c, u32 v)
{
    int was = (c->sr >> 29) & (c->sr >> 30) & 1;
    int now = (v >> 29) & (v >> 30) & 1;
    if (was != now) {
        int i;
        for (i = 0; i < 8; i++) {
            u32 t = c->r[i];
            c->r[i] = c->bank_r[i];
            c->bank_r[i] = t;
        }
    }
    c->sr = v & 0x700083f3u;
}

static void set_fpscr(struct sh4 *c, u32 v)
{
    c->fpscr = v & 0x003fffffu;
    c->front = (v >> 21) & 1;
    host_rounding(c);
}

static void div1(struct sh4 *c, u32 n, u32 m)
{
    u32 q = (c->sr >> 8) & 1, mm = (c->sr >> 9) & 1, old_q = q, before;
    q = RN >> 31;
    RN = (RN << 1) | T;
    before = RN;
    if (old_q == mm) {
        RN -= RM;
        q ^= mm ^ (RN > before);
    } else {
        RN += RM;
        q ^= mm ^ (RN < before);
    }
    c->sr = (c->sr & ~0x101u) | (q << 8) | (q == mm);
}

static void mac_l(struct sh4 *c, u32 n, u32 m)
{
    s64 a = (s32)read32(c, RN), b, mac;
    RN += 4;
    b = (s32)read32(c, RM);
    RM += 4;
    mac = (s64)(((u64)c->mach << 32) | c->macl) + a * b;
    if (c->sr & 2) {
        s64 top = 0x00007fffffffffffLL;
        mac = mac > top ? top : mac < -top - 1 ? -top - 1 : mac;
    }
    c->mach = (u32)((u64)mac >> 32);
    c->macl = (u32)mac;
}

static void mac_w(struct sh4 *c, u32 n, u32 m)
{
    s64 a = (s16)read16(c, RN), b;
    RN += 2;
    b = (s16)read16(c, RM);
    RM += 2;
    if (c->sr & 2) {
        s64 v = (s64)(s32)c->macl + a * b;
        if (v > 0x7fffffffLL || v < -0x80000000LL) {
            c->mach |= 1;
            v = v > 0 ? 0x7fffffffLL : -0x80000000LL;
        }
        c->macl = (u32)v;
    } else {
        s64 mac = (s64)(((u64)c->mach << 32) | c->macl) + a * b;
        c->mach = (u32)((u64)mac >> 32);
        c->macl = (u32)mac;
    }
}

enum { SEE_THROUGH = 1, TINTED = 2 };

static int in_ram(u32 address)
{
    return (address & 0x1c000003u) == 0x0c000000u;
}

/* SEE_THROUGH if every material of an NJS_MODEL has alpha, as Ninja is set to
 * draw it, and TINTED if it gives them a color that isn't theirs */
static u32 looks(struct sh4 *c, u32 model)
{
    u32 mats, count, sets, i, control, keep = 0xffffffffu, set = 0, tint = 0;
    if (!c->glass_mark || !in_ram(model)) {
        return 0;
    }
    control = read32(c, c->attr_at[0]);
    if (control & 0x30) {
        for (i = 0; i < 4; i++) {
            if (read32(c, c->tint_at + i * 4) & 0x7fffffffu) {
                tint = TINTED;
            }
        }
    }
    mats = read32(c, model + 16);
    count = read16(c, model + 22);
    sets = read32(c, model + 12);
    if (!count && in_ram(sets)) {
        /* some models say they have none, and draw with some all the same */
        for (i = read16(c, model + 20); i && i < 257; i--) {
            u32 of = (read16(c, sets + (i - 1) * 24) & 0x3fffu) + 1;
            count = of > count ? of : count;
        }
    }
    if (!count || count > 256 || !in_ram(mats)) {
        return tint;
    }
    if (control & 4) {
        keep = read32(c, c->attr_at[1]);
        set = read32(c, c->attr_at[2]);
    }
    for (i = 0; i < count; i++) {
        if (!(((read32(c, mats + i * 20 + 16) & keep) | set) & 0x100000u)) {
            return tint;
        }
    }
    return tint | SEE_THROUGH;
}

/* the ways a call of a hooked function ends. returns 1 to stop, and 2 for
 * the function to run, from the instruction the hook took the place of, which
 * goes to stop_info */
static int hooked(struct sh4 *c, u32 at)
{
    u32 low = 0, high = c->hook_count, p = at & 0x1fffffffu;
    struct hook *h;
    while (low < high) {
        u32 mid = (low + high) / 2;
        if (c->hooks[mid].address < p) {
            low = mid + 1;
        } else {
            high = mid;
        }
    }
    if (low == c->hook_count || c->hooks[low].address != p) {
        c->stop = STOP_ILLEGAL + 1;
        c->stop_info = at;
        return 1;
    }
    h = &c->hooks[low];
    h->count++;
    switch (h->kind) {
    case HOOK_WATCH:
        if (c->resume != at) {
            c->resume = at;
            c->stop = STOP_HOOK + 1;
            c->stop_info = h->tag;
            return 1;
        }
        c->resume = 0;
        c->stop_info = h->original;
        return 2;
    case HOOK_MARK:
        c->tiles->mark = h->value;
        c->stop_info = h->original;
        return 2;
    case HOOK_END:
        c->stop = STOP_RETURNED + 1;
        return 1;
    case HOOK_HOST:
        c->stop = STOP_HOOK + 1;
        c->stop_info = h->tag;
        return 1;
    case HOOK_LOG:
        if (c->record_count < LOG_SIZE) {
            struct record *w = &c->records[c->record_count++];
            int i;
            w->tag = h->tag;
            w->pc = at;
            w->pr = c->pr;
            for (i = 0; i < 4; i++) {
                w->r[i] = c->r[4 + i];
                w->f[i] = FR.f[4 + i];
            }
            w->stack[0] = read32(c, c->r[15]);
            w->stack[1] = read32(c, c->r[15] + 4);
            w->texlist = c->texlist_pointer ? read32(c, c->texlist_pointer) : 0;
            memcpy(w->m, XF.f, sizeof(w->m));
            w->glass = looks(c, c->r[4]);
            if (w->glass) {
                c->tiles->mark = c->glass_mark + c->record_count - 1;
                c->stop_info = h->original;
                return 2;
            }
        }
        break;
    default:
        break;
    }
    c->r[0] = h->value;
    c->pc = c->pr;
    c->npc = c->pc + 2;
    return 0;
}

static int illegal(struct sh4 *c, u32 op)
{
    c->stop = STOP_ILLEGAL + 1;
    c->stop_info = op;
    return 1;
}

#define DELAYED(to) (c->npc = (to))
#define JUMPED                                                                \
    (c->trace[c->trace_at++ & (TRACE_SIZE - 1)] = at)

static int fpu(struct sh4 *c, u32 op)
{
    u32 n = (op >> 8) & 15, m = (op >> 4) & 15;
    int i;
    switch (op & 15) {
    case 0:
        if (PR_BIT) set_dr(c, n, get_dr(c, n) + get_dr(c, m));
        else FR.f[n] += FR.f[m];
        break;
    case 1:
        if (PR_BIT) set_dr(c, n, get_dr(c, n) - get_dr(c, m));
        else FR.f[n] -= FR.f[m];
        break;
    case 2:
        if (PR_BIT) set_dr(c, n, get_dr(c, n) * get_dr(c, m));
        else FR.f[n] *= FR.f[m];
        break;
    case 3:
        if (PR_BIT) set_dr(c, n, get_dr(c, n) / get_dr(c, m));
        else FR.f[n] /= FR.f[m];
        break;
    case 4:
        if (PR_BIT) SET_T(get_dr(c, n) == get_dr(c, m));
        else SET_T(FR.f[n] == FR.f[m]);
        break;
    case 5:
        if (PR_BIT) SET_T(get_dr(c, n) > get_dr(c, m));
        else SET_T(FR.f[n] > FR.f[m]);
        break;
#define MOVE_IN(a)                                                            \
    if (SZ_BIT) {                                                             \
        u32 *d = pair(c, n), from = (a);                                      \
        d[0] = read32(c, from);                                               \
        d[1] = read32(c, from + 4);                                           \
    } else {                                                                  \
        FR.u[n] = read32(c, (a));                                             \
    }
#define MOVE_OUT(a)                                                           \
    if (SZ_BIT) {                                                             \
        u32 *s = pair(c, m), to = (a);                                        \
        write32(c, to, s[0]);                                                 \
        write32(c, to + 4, s[1]);                                             \
    } else {                                                                  \
        write32(c, (a), FR.u[m]);                                             \
    }
    case 6:
        MOVE_IN(c->r[0] + RM);
        break;
    case 7:
        MOVE_OUT(c->r[0] + RN);
        break;
    case 8:
        MOVE_IN(RM);
        break;
    case 9:
        MOVE_IN(RM);
        RM += SZ_BIT ? 8 : 4;
        break;
    case 10:
        MOVE_OUT(RN);
        break;
    case 11:
        RN -= SZ_BIT ? 8 : 4;
        MOVE_OUT(RN);
        break;
    case 12:
        if (SZ_BIT) {
            u32 *s = pair(c, m), *d = pair(c, n), a = s[0], b = s[1];
            d[0] = a;
            d[1] = b;
        } else {
            FR.u[n] = FR.u[m];
        }
        break;
    case 14: {
        double v = (double)FR.f[0] * FR.f[m] + FR.f[n];
        FR.f[n] = (float)v;
        break;
    }
    case 13:
        switch (m) {
        case 0:
            FR.u[n] = c->fpul;
            break;
        case 1:
            c->fpul = FR.u[n];
            break;
        case 2:
            if (PR_BIT) set_dr(c, n, (double)(s32)c->fpul);
            else FR.f[n] = (float)(s32)c->fpul;
            break;
        case 3:
            c->fpul = (u32)to_int(PR_BIT ? get_dr(c, n) : FR.f[n]);
            break;
        case 4:
            FR.u[n] ^= 0x80000000u;
            break;
        case 5:
            FR.u[n] &= 0x7fffffffu;
            break;
        case 6:
            if (PR_BIT) set_dr(c, n, sqrt(get_dr(c, n)));
            else FR.f[n] = _mm_cvtss_f32(_mm_sqrt_ss(_mm_set_ss(FR.f[n])));
            break;
        case 7:
            FR.f[n] = (float)(1.0 / sqrt((double)FR.f[n]));
            break;
        case 8:
            FR.f[n] = 0.0f;
            break;
        case 9:
            FR.f[n] = 1.0f;
            break;
        case 10: { /* FCNVSD */
            union { u32 u; float f; } v;
            v.u = c->fpul;
            set_dr(c, n, v.f);
            break;
        }
        case 11: { /* FCNVDS */
            union { u32 u; float f; } v;
            v.f = (float)get_dr(c, n);
            c->fpul = v.u;
            break;
        }
        case 14: { /* FIPR FVm,FVn */
            u32 a = n & 12, b = (n & 3) << 2;
            double v = 0;
            for (i = 0; i < 4; i++) {
                v += (double)FR.f[a + i] * FR.f[b + i];
            }
            FR.f[a + 3] = (float)v;
            break;
        }
        case 15:
            if (op == 0xfbfd) { /* FRCHG */
                set_fpscr(c, c->fpscr ^ (1u << 21));
            } else if (op == 0xf3fd) { /* FSCHG */
                c->fpscr ^= 1u << 20;
            } else if (!(n & 1)) { /* FSCA */
                double a = (double)(c->fpul & 0xffff) *
                           (3.14159265358979323846 / 32768.0);
                FR.f[n] = (float)sin(a);
                FR.f[n + 1] = (float)cos(a);
            } else if ((n & 3) == 1) { /* FTRV XMTRX,FVn */
                u32 a = n & 12;
                double v[4];
                int j;
                for (i = 0; i < 4; i++) {
                    v[i] = 0;
                    for (j = 0; j < 4; j++) {
                        v[i] += (double)XF.f[i + j * 4] * FR.f[a + j];
                    }
                }
                for (i = 0; i < 4; i++) {
                    FR.f[a + i] = (float)v[i];
                }
            } else {
                return illegal(c, op);
            }
            break;
        default:
            return illegal(c, op);
        }
        break;
    default:
        return illegal(c, op);
    }
    return 0;
}

static int zero_group(struct sh4 *c, u32 op, u32 at)
{
    u32 n = (op >> 8) & 15, m = (op >> 4) & 15;
    switch (op & 15) {
    case 2:
        if (m >= 8) {
            RN = c->bank_r[m - 8];
            break;
        }
        switch (m) {
        case 0: RN = c->sr; break;
        case 1: RN = c->gbr; break;
        case 2: RN = c->vbr; break;
        case 3: RN = c->ssr; break;
        case 4: RN = c->spc; break;
        default: return illegal(c, op);
        }
        break;
    case 3:
        switch (m) {
        case 0: /* BSRF */
            JUMPED;
            c->pr = at + 4;
            DELAYED(at + 4 + RN);
            break;
        case 2: /* BRAF */
            DELAYED(at + 4 + RN);
            break;
        case 8: /* PREF: a store queue goes to memory */
            /* area 3 is RAM, and area 4 the tile accelerator */
            if ((RN >> 26) == 0x38) {
                u32 area = (c->qacr[(RN >> 5) & 1] >> 2) & 7;
                const u32 *from = &c->sq[(RN >> 2) & 8];
                if (area == 3) {
                    memcpy(c->ram + (RN & (RAM_SIZE - 32)), from, 32);
                } else if (area == 4) {
                    tiles_send(c->tiles, RN & 0x3ffffe0u, from);
                }
            }
            break;
        case 9: case 10: case 11: /* OCBI, OCBP, OCBWB */
            break;
        case 12: /* MOVCA.L */
            write32(c, RN, c->r[0]);
            break;
        default:
            return illegal(c, op);
        }
        break;
    case 4: write8(c, c->r[0] + RN, (u8)RM); break;
    case 5: write16(c, c->r[0] + RN, (u16)RM); break;
    case 6: write32(c, c->r[0] + RN, RM); break;
    case 7: c->macl = RN * RM; break;
    case 8:
        switch (op) {
        case 0x0008: SET_T(0); break;
        case 0x0018: SET_T(1); break;
        case 0x0028: c->mach = c->macl = 0; break;
        case 0x0038: break;
        case 0x0048: c->sr &= ~2u; break;
        case 0x0058: c->sr |= 2u; break;
        default: return illegal(c, op);
        }
        break;
    case 9:
        switch (m) {
        case 0: break;
        case 1: c->sr &= ~0x301u; break;
        case 2: RN = T; break;
        default: return illegal(c, op);
        }
        break;
    case 10:
        switch (m) {
        case 0: RN = c->mach; break;
        case 1: RN = c->macl; break;
        case 2: RN = c->pr; break;
        case 3: RN = c->sgr; break;
        case 5: RN = c->fpul; break;
        case 6: RN = c->fpscr; break;
        case 15: RN = c->dbr; break;
        default: return illegal(c, op);
        }
        break;
    case 11:
        switch (op) {
        case 0x000b: /* RTS */
            DELAYED(c->pr);
            break;
        case 0x001b: break; /* SLEEP */
        case 0x002b: /* RTE */
            DELAYED(c->spc);
            set_sr(c, c->ssr);
            break;
        default: return illegal(c, op);
        }
        break;
    case 12: RN = (u32)(s32)(s8)read8(c, c->r[0] + RM); break;
    case 13: RN = (u32)(s32)(s16)read16(c, c->r[0] + RM); break;
    case 14: RN = read32(c, c->r[0] + RM); break;
    case 15: mac_l(c, n, m); break;
    default: return illegal(c, op);
    }
    return 0;
}

static int four_group(struct sh4 *c, u32 op, u32 at)
{
    u32 n = (op >> 8) & 15, m = (op >> 4) & 15, v;
    switch (op & 0xff) {
    case 0x00: case 0x20: v = RN >> 31; RN <<= 1; SET_T(v); break;
    case 0x01: v = RN & 1; RN >>= 1; SET_T(v); break;
    case 0x21: v = RN & 1; RN = (u32)((s32)RN >> 1); SET_T(v); break;
    case 0x04: RN = (RN << 1) | (RN >> 31); SET_T(RN & 1); break;
    case 0x05: v = RN & 1; RN = (RN >> 1) | (v << 31); SET_T(v); break;
    case 0x24: v = RN >> 31; RN = (RN << 1) | T; SET_T(v); break;
    case 0x25: v = RN & 1; RN = (RN >> 1) | (T << 31); SET_T(v); break;
    case 0x08: RN <<= 2; break;
    case 0x18: RN <<= 8; break;
    case 0x28: RN <<= 16; break;
    case 0x09: RN >>= 2; break;
    case 0x19: RN >>= 8; break;
    case 0x29: RN >>= 16; break;
    case 0x10: RN--; SET_T(RN == 0); break;
    case 0x11: SET_T((s32)RN >= 0); break;
    case 0x15: SET_T((s32)RN > 0); break;
    case 0x1b: v = read8(c, RN); SET_T(v == 0); write8(c, RN, (u8)(v | 0x80)); break;
    case 0x0b: /* JSR */
        JUMPED;
        c->pr = at + 4;
        DELAYED(RN);
        break;
    case 0x2b: DELAYED(RN); break;
    case 0x02: RN -= 4; write32(c, RN, c->mach); break;
    case 0x12: RN -= 4; write32(c, RN, c->macl); break;
    case 0x22: RN -= 4; write32(c, RN, c->pr); break;
    case 0x32: RN -= 4; write32(c, RN, c->sgr); break;
    case 0x52: RN -= 4; write32(c, RN, c->fpul); break;
    case 0x62: RN -= 4; write32(c, RN, c->fpscr); break;
    case 0xf2: RN -= 4; write32(c, RN, c->dbr); break;
    case 0x03: RN -= 4; write32(c, RN, c->sr); break;
    case 0x13: RN -= 4; write32(c, RN, c->gbr); break;
    case 0x23: RN -= 4; write32(c, RN, c->vbr); break;
    case 0x33: RN -= 4; write32(c, RN, c->ssr); break;
    case 0x43: RN -= 4; write32(c, RN, c->spc); break;
    case 0x06: c->mach = read32(c, RN); RN += 4; break;
    case 0x16: c->macl = read32(c, RN); RN += 4; break;
    case 0x26: c->pr = read32(c, RN); RN += 4; break;
    case 0x56: c->fpul = read32(c, RN); RN += 4; break;
    case 0x66: v = read32(c, RN); RN += 4; set_fpscr(c, v); break;
    case 0xf6: c->dbr = read32(c, RN); RN += 4; break;
    case 0x07: v = read32(c, RN); RN += 4; set_sr(c, v); break;
    case 0x17: c->gbr = read32(c, RN); RN += 4; break;
    case 0x27: c->vbr = read32(c, RN); RN += 4; break;
    case 0x37: c->ssr = read32(c, RN); RN += 4; break;
    case 0x47: c->spc = read32(c, RN); RN += 4; break;
    case 0x0a: c->mach = RN; break;
    case 0x1a: c->macl = RN; break;
    case 0x2a: c->pr = RN; break;
    case 0x5a: c->fpul = RN; break;
    case 0x6a: set_fpscr(c, RN); break;
    case 0xfa: c->dbr = RN; break;
    case 0x0e: set_sr(c, RN); break;
    case 0x1e: c->gbr = RN; break;
    case 0x2e: c->vbr = RN; break;
    case 0x3e: c->ssr = RN; break;
    case 0x4e: c->spc = RN; break;
    default:
        switch (op & 15) {
        case 0x0c: { /* SHAD */
            s32 s = (s32)RM;
            if (s >= 0) RN <<= (s & 31);
            else if ((s & 31) == 0) RN = (u32)((s32)RN >> 31);
            else RN = (u32)((s32)RN >> (32 - (s & 31)));
            break;
        }
        case 0x0d: { /* SHLD */
            s32 s = (s32)RM;
            if (s >= 0) RN <<= (s & 31);
            else if ((s & 31) == 0) RN = 0;
            else RN >>= (32 - (s & 31));
            break;
        }
        case 0x0f: mac_w(c, n, m); break;
        case 0x03:
            if (op & 0x80) { RN -= 4; write32(c, RN, c->bank_r[m & 7]); break; }
            return illegal(c, op);
        case 0x07:
            if (op & 0x80) { c->bank_r[m & 7] = read32(c, RN); RN += 4; break; }
            return illegal(c, op);
        case 0x0e:
            if (op & 0x80) { c->bank_r[m & 7] = RN; break; }
            return illegal(c, op);
        default: return illegal(c, op);
        }
    }
    return 0;
}

API int sh4_run(struct sh4 *c, u32 pc, u64 limit)
{
    u32 host_csr = _mm_getcsr();
    u64 left = limit;
    c->stop = 0;
    c->pc = pc;
    c->npc = pc + 2;
    host_rounding(c);
    while (left) {
        u32 at = c->pc, n, m, v;
        u32 op = *(u16 *)(c->ram + (at & (RAM_SIZE - 1)));
        left--;
        if (!IS_RAM(at)) {
            c->stop = STOP_BAD_ADDRESS + 1;
            c->stop_info = at;
            break;
        }
        c->pc = c->npc;
        c->npc = c->pc + 2;
    decode:
        n = (op >> 8) & 15;
        m = (op >> 4) & 15;
        switch (op >> 12) {
        case 0x0: zero_group(c, op, at); break;
        case 0x1: write32(c, RN + (op & 15) * 4, RM); break;
        case 0x2:
            switch (op & 15) {
            case 0: write8(c, RN, (u8)RM); break;
            case 1: write16(c, RN, (u16)RM); break;
            case 2: write32(c, RN, RM); break;
            case 4: v = RM; RN -= 1; write8(c, RN, (u8)v); break;
            case 5: v = RM; RN -= 2; write16(c, RN, (u16)v); break;
            case 6: v = RM; RN -= 4; write32(c, RN, v); break;
            case 7:
                v = ((RN >> 31) << 8) | ((RM >> 31) << 9) |
                    ((RN >> 31) ^ (RM >> 31));
                c->sr = (c->sr & ~0x301u) | v;
                break;
            case 8: SET_T((RN & RM) == 0); break;
            case 9: RN &= RM; break;
            case 10: RN ^= RM; break;
            case 11: RN |= RM; break;
            case 12:
                v = RN ^ RM;
                SET_T(!(v & 0xff000000u) || !(v & 0xff0000u) ||
                      !(v & 0xff00u) || !(v & 0xffu));
                break;
            case 13: RN = (RN >> 16) | (RM << 16); break;
            case 14: c->macl = (u32)(u16)RN * (u16)RM; break;
            case 15: c->macl = (u32)((s32)(s16)RN * (s16)RM); break;
            default: illegal(c, op);
            }
            break;
        case 0x3:
            switch (op & 15) {
            case 0: SET_T(RN == RM); break;
            case 2: SET_T(RN >= RM); break;
            case 3: SET_T((s32)RN >= (s32)RM); break;
            case 4: div1(c, n, m); break;
            case 5: {
                u64 p = (u64)RN * RM;
                c->mach = (u32)(p >> 32);
                c->macl = (u32)p;
                break;
            }
            case 6: SET_T(RN > RM); break;
            case 7: SET_T((s32)RN > (s32)RM); break;
            case 8: RN -= RM; break;
            case 10: {
                u32 a = RN - RM, b = a - T;
                v = RN < a || a < b;
                RN = b;
                SET_T(v);
                break;
            }
            case 11: {
                u32 d = RN - RM;
                v = ((RN ^ RM) & (RN ^ d)) >> 31;
                RN = d;
                SET_T(v);
                break;
            }
            case 12: RN += RM; break;
            case 13: {
                u64 p = (u64)((s64)(s32)RN * (s32)RM);
                c->mach = (u32)(p >> 32);
                c->macl = (u32)p;
                break;
            }
            case 14: {
                u32 a = RN + RM, b = a + T;
                v = a < RN || b < a;
                RN = b;
                SET_T(v);
                break;
            }
            case 15: {
                u32 s = RN + RM;
                v = (~(RN ^ RM) & (RN ^ s)) >> 31;
                RN = s;
                SET_T(v);
                break;
            }
            default: illegal(c, op);
            }
            break;
        case 0x4: four_group(c, op, at); break;
        case 0x5: RN = read32(c, RM + (op & 15) * 4); break;
        case 0x6:
            switch (op & 15) {
            case 0: RN = (u32)(s32)(s8)read8(c, RM); break;
            case 1: RN = (u32)(s32)(s16)read16(c, RM); break;
            case 2: RN = read32(c, RM); break;
            case 3: RN = RM; break;
            case 4: v = (u32)(s32)(s8)read8(c, RM); RM += 1; RN = v; break;
            case 5: v = (u32)(s32)(s16)read16(c, RM); RM += 2; RN = v; break;
            case 6: v = read32(c, RM); RM += 4; RN = v; break;
            case 7: RN = ~RM; break;
            case 8: v = RM; RN = (v & 0xffff0000u) | ((v & 0xff) << 8) | ((v >> 8) & 0xff); break;
            case 9: v = RM; RN = (v << 16) | (v >> 16); break;
            case 10: {
                u32 a = 0u - RM, b = a - T;
                v = 0 < a || a < b;
                RN = b;
                SET_T(v);
                break;
            }
            case 11: RN = 0u - RM; break;
            case 12: RN = RM & 0xff; break;
            case 13: RN = RM & 0xffff; break;
            case 14: RN = (u32)(s32)(s8)RM; break;
            case 15: RN = (u32)(s32)(s16)RM; break;
            }
            break;
        case 0x7: RN += (u32)(s32)(s8)op; break;
        case 0x8: {
            u32 d = op & 15, to = at + 4 + (u32)((s32)(s8)op * 2);
            switch (n) {
            case 0: write8(c, RM + d, (u8)c->r[0]); break;
            case 1: write16(c, RM + d * 2, (u16)c->r[0]); break;
            case 4: c->r[0] = (u32)(s32)(s8)read8(c, RM + d); break;
            case 5: c->r[0] = (u32)(s32)(s16)read16(c, RM + d * 2); break;
            case 8: SET_T(c->r[0] == (u32)(s32)(s8)op); break;
            case 9: if (T) { c->pc = to; c->npc = to + 2; } break;
            case 11: if (!T) { c->pc = to; c->npc = to + 2; } break;
            case 13: if (T) DELAYED(to); break;
            case 15: if (!T) DELAYED(to); break;
            default: illegal(c, op);
            }
            break;
        }
        case 0x9: RN = (u32)(s32)(s16)read16(c, at + 4 + (op & 0xff) * 2); break;
        case 0xa: DELAYED(at + 4 + (u32)(((s32)(op << 20) >> 20) * 2)); break;
        case 0xb:
            JUMPED;
            c->pr = at + 4;
            DELAYED(at + 4 + (u32)(((s32)(op << 20) >> 20) * 2));
            break;
        case 0xc: {
            u32 d = op & 0xff;
            switch (n) {
            case 0: write8(c, c->gbr + d, (u8)c->r[0]); break;
            case 1: write16(c, c->gbr + d * 2, (u16)c->r[0]); break;
            case 2: write32(c, c->gbr + d * 4, c->r[0]); break;
            case 4: c->r[0] = (u32)(s32)(s8)read8(c, c->gbr + d); break;
            case 5: c->r[0] = (u32)(s32)(s16)read16(c, c->gbr + d * 2); break;
            case 6: c->r[0] = read32(c, c->gbr + d * 4); break;
            case 7: c->r[0] = (at & ~3u) + 4 + d * 4; break;
            case 8: SET_T((c->r[0] & d) == 0); break;
            case 9: c->r[0] &= d; break;
            case 10: c->r[0] ^= d; break;
            case 11: c->r[0] |= d; break;
            case 12: SET_T((read8(c, c->gbr + c->r[0]) & d) == 0); break;
            case 13: v = c->gbr + c->r[0]; write8(c, v, (u8)(read8(c, v) & d)); break;
            case 14: v = c->gbr + c->r[0]; write8(c, v, (u8)(read8(c, v) ^ d)); break;
            case 15: v = c->gbr + c->r[0]; write8(c, v, (u8)(read8(c, v) | d)); break;
            default: illegal(c, op);
            }
            break;
        }
        case 0xd: RN = read32(c, (at & ~3u) + 4 + (op & 0xff) * 4); break;
        case 0xe: RN = (u32)(s32)(s8)op; break;
        default:
            if (op == HOOK_OPCODE) {
                if (hooked(c, at) == 2) {
                    op = c->stop_info;
                    goto decode;
                }
            } else {
                fpu(c, op);
            }
            break;
        }
        if (c->stop) {
            break;
        }
    }
    c->steps += limit - left;
    _mm_setcsr(host_csr);
    if (!c->stop) {
        return STOP_STEPS;
    }
    return (int)c->stop - 1;
}

API void sh4_destroy(struct sh4 *c)
{
    if (c) {
        sound_destroy(c->sound);
        free(c->tiles);
        free(c->ram);
        free(c->vram);
        free(c->aram);
        free(c->pvr_regs);
        free(c);
    }
}

API struct sh4 *sh4_create(void)
{
    struct sh4 *c = calloc(1, sizeof(struct sh4));
    if (!c) {
        return NULL;
    }
    c->ram = calloc(1, RAM_SIZE + 16);
    c->vram = calloc(1, VRAM_SIZE + 16);
    c->aram = calloc(1, ARAM_SIZE + 16);
    c->pvr_regs = calloc(1, PVR_REGS_SIZE + 16);
    c->tiles = calloc(1, sizeof(struct tiles));
    if (c->aram) {
        c->sound = sound_create(c->aram);
    }
    if (!c->ram || !c->vram || !c->aram || !c->pvr_regs || !c->tiles ||
        !c->sound) {
        sh4_destroy(c);
        return NULL;
    }
    c->sr = 0x60000000u; /* as a reset leaves it: on bank 1, which the drawing code leaves and returns to */
    c->fpscr = 0x00040001u;
    return c;
}

/* put a hook over the function at address. a second hook there replaces the
 * first. returns 0 when there's no room */
API int sh4_hook(struct sh4 *c, u32 address, u32 kind, u32 value, u32 tag)
{
    u32 p = address & 0x1fffffffu, i = 0;
    u16 *code = (u16 *)(c->ram + (p & (RAM_SIZE - 1)));
    while (i < c->hook_count && c->hooks[i].address < p) {
        i++;
    }
    if (i == c->hook_count || c->hooks[i].address != p) {
        if (c->hook_count == HOOKS) {
            return 0;
        }
        memmove(&c->hooks[i + 1], &c->hooks[i],
                (c->hook_count - i) * sizeof(struct hook));
        c->hook_count++;
        memset(&c->hooks[i], 0, sizeof(struct hook));
        c->hooks[i].address = p;
        c->hooks[i].original = *code;
    }
    c->hooks[i].kind = kind;
    c->hooks[i].value = value;
    c->hooks[i].tag = tag;
    *code = HOOK_OPCODE;
    return 1;
}

API u32 sh4_size(void)
{
    return (u32)sizeof(struct sh4);
}

API u8 *sh4_memory(struct sh4 *c, int which)
{
    return which == 0   ? c->ram
           : which == 1 ? c->vram
           : which == 2 ? c->aram
                        : c->pvr_regs;
}

API struct tiles *sh4_tiles(struct sh4 *c)
{
    return c->tiles;
}

API struct sound *sh4_sound(struct sh4 *c)
{
    return c->sound;
}
