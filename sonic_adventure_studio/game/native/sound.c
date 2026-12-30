/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * The console's sound chip: an ARM7 that runs the game's own sound driver out
 * of 2 MB of sound memory, 64 voices, a DSP for its effects, and timers. The
 * driver decides everything that is heard. This plays what it writes to the
 * chip's registers. The game's music and voices, which its disc library
 * streams from ADX files, are decoded and mixed in here.
 *
 * It has no code or data of any game in it. NOTICE.txt says whose tables and
 * filter curve these are. */
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "console.h"

#define RATE 44100.0
#define VOICES 64
#define LEVELS 1024.0
/* instructions of the sound CPU to a sample. the memory it waits for leaves
 * the console's about as many */
#define ARM_PER_SAMPLE 96
#define ARM_PER_POLL 4
#define BUFFER 65536u /* samples made and not yet taken */
#define STREAMS 2
#define PI 3.14159265358979323846

enum { ATTACK, DECAY1, DECAY2, RELEASE, OFF };

/* the time in ms an envelope takes over its whole range by rate, 0 to hold
 * and -1 for at once */
static const double ATTACK_MS[64] = {
    0,    0,    8100, 6900, 6000, 4800, 4000, 3400, 3000, 2400, 2000,
    1700, 1500, 1200, 1000, 860,  760,  600,  500,  430,  380,  300,
    250,  220,  190,  150,  130,  110,  95,   76,   63,   55,   47,
    38,   31,   27,   24,   19,   15,   13,   12,   9.4,  7.9,  6.8,
    6.0,  4.7,  3.8,  3.4,  3.0,  2.4,  2.0,  1.8,  1.6,  1.3,  1.1,
    0.93, 0.85, 0.65, 0.53, 0.44, 0.40, 0.35, -1,   -1};
static const double DECAY_MS[64] = {
    0,     0,     118200, 101300, 88600, 70900, 59100, 50700, 44300, 35500,
    29600, 25300, 22200,  17700,  14800, 12700, 11100, 8900,  7400,  6300,
    5500,  4400,  3700,   3200,   2800,  2200,  1800,  1600,  1400,  1100,
    920,   790,   690,    550,    460,   390,   340,   270,   230,   200,
    170,   140,   110,    98,     85,    68,    57,    49,    43,    34,
    28,    25,    22,     18,     14,    12,    11,    8.5,   7.1,   6.1,
    5.4,   4.3,   3.6,    3.1};
static const double LFO_HZ[32] = {
    0.17, 0.19, 0.23, 0.27, 0.34, 0.39, 0.45, 0.55, 0.68, 0.78, 0.92,
    1.10, 1.39, 1.60, 1.87, 2.27, 2.87, 3.31, 3.92, 4.79, 6.15, 7.18,
    8.60, 10.8, 14.4, 17.2, 21.5, 28.7, 43.1, 57.4, 86.1, 172.3};
static const double PITCH_CENTS[8] = {0,    7.0,   13.5,  27.0,
                                      55.0, 112.0, 230.0, 494.0};
static const double LEVEL_DB[8] = {0, 0.4, 0.8, 1.5, 3.0, 6.0, 12.0, 24.0};

static const int ADPCM_SIZE[8] = {1, 3, 5, 7, 9, 11, 13, 15};
static const int ADPCM_SCALE[8] = {230, 230, 230, 230, 307, 409, 512, 614};

struct voice {
    int phase, on, looped, dirty;
    double position, step;
    /* what the registers say */
    u32 start, loop_start, loop_end, format, loops, link;
    double level, attack, decay1, decay2, release, decay_level;
    float gain, left, right, send;
    u32 input;
    double lfo, lfo_step, pitch_depth, level_depth;
    u32 pitch_wave, level_wave, noise;
    int filtered, filter_phase, filter_at;
    double cutoff, cutoffs[5], filter_rates[4], damping;
    double filter_gain, filter_b1, filter_b2, y1, y2;
    /* ADPCM, which decodes in order */
    u32 decoded;
    int value, quant, previous, loop_saved, loop_value, loop_quant;
};

struct step { /* of the DSP's program */
    u8 tra, twt, twa, xsel, ysel, ira, iwt, iwa, table, mwt, mrd, ewt, ewa;
    u8 adrl, frcl, shift, yrl, negb, zero, bsel, nofl, masa, adreb, nxadr;
};

struct arm {
    u32 r[16];
    u32 cpsr, spsr[6];
    u32 bank[6][7]; /* r8 to r14 of user, FIQ, IRQ, supervisor, abort, undefined */
    int running;
    u64 count;
};

struct stream {
    u8 *data;
    u32 size, at, first; /* the next block, and the first */
    u32 channels, block, samples, played;
    double rate;
    int on, ended, paused, loops;
    u32 loop_start, loop_end;
    int c1, c2, s1[2], s2[2];
    s16 out[2][32]; /* the block decoded last */
    u32 out_at, out_count;
    double part; /* between now and next */
    s16 now[2], next[2];
    float gain;
};

struct sound {
    u8 *memory;
    u16 regs[0x8000 / 4]; /* one for each word of the registers */
    struct voice voices[VOICES];
    struct arm arm;
    u32 enabled, pending; /* the sound CPU's interrupts */
    u32 timers[3];
    u32 clock; /* samples made */
    struct step steps[128];
    u32 dsp_steps, dsp_dirty, dec;
    int temp[128], mems[32], mixs[16];
    u32 poll;
    s16 *buffer;
    u32 made, taken;
    struct stream streams[STREAMS];
    float volume, stream_volume;
    float gains[(int)LEVELS + 2];
};

static double decibels(double db)
{
    return pow(10.0, db / 20.0);
}

static u32 reg(const struct sound *s, u32 at)
{
    return s->regs[at / 4];
}

static double per_sample(double ms)
{
    return ms == 0 ? 0 : ms < 0 ? LEVELS : LEVELS / (ms * RATE / 1000.0);
}

static double send_gain(u32 level)
{
    return level ? decibels(-3.0 * (15 - (int)level)) : 0;
}

static void pan(u32 at, double *left, double *right)
{
    *left = *right = 1;
    if (at & 15) {
        double away = (at & 15) == 15 ? 0 : decibels(-3.0 * (at & 15));
        *(at & 16 ? right : left) *= away;
    }
}

static int clamp16(int x)
{
    return x > 32767 ? 32767 : x < -32768 ? -32768 : x;
}

/* voices ------------------------------------------------------------------ */

static int rate_of(u32 r, int scale)
{
    int x = r ? (int)(2 * r) + scale : 0;
    return x < 0 ? 0 : x > 63 ? 63 : x;
}

/* read a voice's registers again */
static void voice_set(struct sound *s, u32 n)
{
    struct voice *v = &s->voices[n];
    const u16 *r = &s->regs[n * 32];
    int octave = (int)((r[6] >> 11 & 15) ^ 8) - 8, krs = r[5] >> 10 & 15, scale;
    double left, right, level;
    int i;

    v->dirty = 0;
    v->start = (r[0] & 0x7fu) << 16 | r[1];
    v->format = r[0] >> 7 & 3;
    v->loops = r[0] >> 9 & 1;
    v->loop_start = r[2];
    v->loop_end = r[3];
    v->link = r[5] >> 14 & 1;
    v->step = ldexp(1024 + (r[6] & 0x3ff), octave - 10);
    scale = krs == 15 ? 0 : 2 * (octave + krs) + (r[6] >> 9 & 1);
    v->attack = per_sample(ATTACK_MS[rate_of(r[4] & 31, scale)]);
    v->decay1 = per_sample(DECAY_MS[rate_of(r[4] >> 6 & 31, scale)]);
    v->decay2 = per_sample(DECAY_MS[rate_of(r[4] >> 11 & 31, scale)]);
    v->release = per_sample(DECAY_MS[rate_of(r[5] & 31, scale)]);
    v->decay_level = (r[5] >> 5 & 31) * 32.0;
    v->lfo_step = LFO_HZ[r[7] >> 10 & 31] / RATE;
    if (r[7] & 0x8000) {
        v->lfo = 0;
        v->lfo_step = 0;
    }
    v->pitch_wave = r[7] >> 8 & 3;
    v->pitch_depth = PITCH_CENTS[r[7] >> 5 & 7];
    v->level_wave = r[7] >> 3 & 3;
    v->level_depth = LEVEL_DB[r[7] & 7];
    level = r[10] & 0x40 ? 1 : decibels(-0.375 * (r[10] >> 8));
    pan(r[9] & 31, &left, &right);
    v->gain = (float)level;
    v->left = (float)(left * send_gain(r[9] >> 8 & 15));
    v->right = (float)(right * send_gain(r[9] >> 8 & 15));
    v->send = (float)send_gain(r[8] >> 4 & 15);
    v->input = r[8] & 15;
    v->filtered = !(r[10] & 0x20);
    for (i = 0; i < 5; i++) {
        v->cutoffs[i] = r[11 + i] & 0x1fff;
    }
    /* the filter's envelope runs over 8192 levels, eight times the other's */
    v->filter_rates[0] = 8 * per_sample(DECAY_MS[rate_of(r[16] >> 8 & 31, scale)]);
    v->filter_rates[1] = 8 * per_sample(DECAY_MS[rate_of(r[16] & 31, scale)]);
    v->filter_rates[2] = 8 * per_sample(DECAY_MS[rate_of(r[17] >> 8 & 31, scale)]);
    v->filter_rates[3] = 8 * per_sample(DECAY_MS[rate_of(r[17] & 31, scale)]);
    i = r[10] & 31;
    v->damping = i < 4    ? 1.5 - i / 8.0
                 : i < 12 ? 1 - (i - 4) / 16.0
                 : i < 20 ? 0.5 - (i - 12) / 32.0
                          : 0.25 - (i - 20) / 64.0;
    v->filter_at = -1;
}

static void voice_start(struct sound *s, u32 n)
{
    struct voice *v = &s->voices[n];

    voice_set(s, n);
    v->on = 1;
    v->phase = ATTACK;
    v->looped = 0;
    v->position = 0;
    v->level = 0x280;
    v->lfo = 0;
    v->noise = 0x12345u + n;
    v->filter_phase = ATTACK;
    v->cutoff = v->cutoffs[0];
    v->y1 = v->y2 = 0;
    v->decoded = 0;
    v->value = v->previous = 0;
    v->quant = 0x7f;
    v->loop_saved = 0;
}

/* a register's key bits take effect for every voice at once */
static void voices_key(struct sound *s)
{
    u32 n;
    for (n = 0; n < VOICES; n++) {
        struct voice *v = &s->voices[n];
        int key = s->regs[n * 32] >> 14 & 1;
        if (key && (!v->on || v->phase == RELEASE)) {
            voice_start(s, n);
        } else if (!key && v->on && v->phase != RELEASE) {
            v->phase = RELEASE;
            v->filter_phase = RELEASE;
        }
        s->regs[n * 32] &= 0x7fff;
    }
}

static void adpcm(u32 code, int *value, int *quant)
{
    int change = *quant * ADPCM_SIZE[code & 7] / 8;
    change = change > 0x7fff ? 0x7fff : change;
    *value = clamp16(*value + (code & 8 ? -change : change));
    *quant = *quant * ADPCM_SCALE[code & 7] >> 8;
    *quant = *quant < 0x7f ? 0x7f : *quant > 0x6000 ? 0x6000 : *quant;
}

static u32 nibble(const struct sound *s, const struct voice *v, u32 n)
{
    return s->memory[(v->start + n / 2) & (ARAM_SIZE - 1)] >> (n & 1 ? 4 : 0) & 15;
}

static int voice_sample(struct sound *s, struct voice *v, u32 at)
{
    if (v->format == 0) {
        u32 a = (v->start + 2 * at) & (ARAM_SIZE - 1) & ~1u;
        return *(s16 *)(s->memory + a);
    }
    if (v->format == 1) {
        return (s8)s->memory[(v->start + at) & (ARAM_SIZE - 1)] * 256;
    }
    while (v->decoded <= at) {
        if (v->loops && v->decoded == v->loop_start && !v->loop_saved) {
            v->loop_value = v->value;
            v->loop_quant = v->quant;
            v->loop_saved = 1;
        }
        v->previous = v->value;
        adpcm(nibble(s, v, v->decoded), &v->value, &v->quant);
        v->decoded++;
    }
    return at + 1 == v->decoded ? v->value : v->previous;
}

static double wave(const struct voice *v, u32 kind, int both)
{
    double p = v->lfo, noise = (v->noise >> 8 & 0xffff) / 32768.0 - 1.0;
    switch (kind) {
    case 0:
        return both ? 2 * p - 1 : 1 - p;
    case 1:
        return p < 0.5 ? 1.0 : both ? -1.0 : 0.0;
    case 2:
        if (!both) {
            return p < 0.5 ? 1 - 2 * p : 2 * p - 1;
        }
        return p < 0.25 ? 4 * p : p < 0.75 ? 2 - 4 * p : 4 * p - 4;
    default:
        return both ? noise : (noise + 1) / 2;
    }
}

/* two poles. the cutoff is a float of 4 bits of exponent over 9 of mantissa */
static double filter(struct voice *v, double x)
{
    double target = v->cutoffs[v->filter_phase + 1];
    double rate = v->filter_rates[v->filter_phase], y;
    int at;

    if (v->cutoff < target) {
        v->cutoff = v->cutoff + rate < target ? v->cutoff + rate : target;
    } else if (v->cutoff > target) {
        v->cutoff = v->cutoff - rate > target ? v->cutoff - rate : target;
    }
    if (v->cutoff == target && v->filter_phase < DECAY2) {
        v->filter_phase++;
    }
    at = (int)v->cutoff;
    if (at != v->filter_at) {
        double f = ldexp(512 + (at & 511), (at >> 9) - 25);
        v->filter_gain = f * f;
        v->filter_b1 = 2 - f * v->damping - f * f;
        v->filter_b2 = 1 - f * v->damping;
        v->filter_at = at;
    }
    y = v->filter_gain * x + v->filter_b1 * v->y1 - v->filter_b2 * v->y2;
    y = y > 1 ? 1 : y < -1 ? -1 : y;
    v->y2 = v->y1;
    v->y1 = y;
    return y;
}

static void voice_mix(struct sound *s, u32 n, float *left, float *right)
{
    struct voice *v = &s->voices[n];
    double pitch = 1, x, part;
    float out;
    u32 at;
    int a, b, whole;

    if (v->dirty) {
        voice_set(s, n);
    }
    if (v->position >= v->loop_end) {
        double length = (double)v->loop_end - v->loop_start;
        double past = v->position - v->loop_end;
        v->looped = 1;
        if (!v->loops || length <= 0) {
            v->on = 0;
            v->phase = RELEASE;
            v->level = LEVELS - 1;
            return;
        }
        v->position = v->loop_start + (past < length ? past : fmod(past, length));
        if (v->format == 2 && v->loop_saved) {
            v->value = v->loop_value;
            v->quant = v->loop_quant;
        }
        if (v->format >= 2) {
            v->decoded = v->loop_start;
        }
    }
    at = (u32)v->position;
    part = v->position - at;
    if (at + 1 < v->loop_end) {
        b = voice_sample(s, v, at + 1);
        a = v->format >= 2 ? v->previous : voice_sample(s, v, at);
    } else {
        a = b = voice_sample(s, v, at);
        if (v->loops) {
            if (v->format < 2) {
                b = voice_sample(s, v, v->loop_start);
            } else if (v->loop_saved) {
                int quant = v->loop_quant;
                b = v->loop_value;
                adpcm(nibble(s, v, v->loop_start), &b, &quant);
            }
        }
    }
    x = (a + (b - a) * part) / 32768.0;
    switch (v->phase) {
    case ATTACK:
        v->level -= v->attack;
        if (v->level <= 0) {
            v->level = 0;
            if (!v->link) {
                v->phase = DECAY1;
            }
        }
        if (v->link && v->position >= v->loop_start) {
            v->phase = DECAY1;
        }
        break;
    case DECAY1:
        v->level += v->decay1;
        if (v->level >= v->decay_level) {
            v->phase = DECAY2;
        }
        break;
    case DECAY2:
        v->level += v->decay2;
        break;
    default:
        v->level += v->release;
        break;
    }
    if (v->level >= LEVELS - 1 && v->phase != ATTACK) {
        v->level = LEVELS - 1;
        v->on = 0;
        return;
    }
    out = v->gain;
    if (v->pitch_depth || v->level_depth) {
        u32 was = (u32)(v->lfo * 256);
        if (v->pitch_depth) {
            pitch = pow(2.0, wave(v, v->pitch_wave, 1) * v->pitch_depth / 1200.0);
        }
        if (v->level_depth) {
            out *= (float)decibels(-wave(v, v->level_wave, 0) * v->level_depth);
        }
        v->lfo += v->lfo_step;
        if (v->lfo >= 1) {
            v->lfo -= 1;
        }
        if ((u32)(v->lfo * 256) != was) {
            v->noise = v->noise * 1103515245u + 12345u;
        }
    }
    if (v->filtered) {
        x = filter(v, x);
    }
    whole = (int)v->level;
    out *= (float)x * (s->gains[whole] + (s->gains[whole + 1] - s->gains[whole]) * (float)(v->level - whole));
    *left += out * v->left;
    *right += out * v->right;
    if (v->send > 0) {
        s->mixs[v->input] += (int)(out * v->send * 32768.0f) * 16;
    }
    v->position += v->step * pitch;
}

/* the DSP ------------------------------------------------------------------ */

static int sign(int x, int bits)
{
    u32 m = 1u << (bits - 1), v = (u32)x & ((m << 1) - 1);
    return (int)((v ^ m) - m);
}

/* its ring keeps 24 bits as a float of 16 */
static u16 pack(int x)
{
    u32 v = (u32)x & 0xffffff, s = v >> 23, shift = 0;
    while (shift < 12 && (v >> (22 - shift) & 1) == s) {
        shift++;
    }
    return (u16)(s << 15 | shift << 11 | (shift < 12 ? v >> (11 - shift) & 0x7ff : v & 0x7ff));
}

static int unpack(u16 w)
{
    u32 s = w >> 15, shift = w >> 11 & 15, v = s << 23 | (w & 0x7ffu) << 11;
    if (shift < 12) {
        v |= (s ^ 1) << 22;
    } else {
        v |= s << 22;
        shift = 11;
    }
    return sign((int)v, 24) >> shift;
}

static void dsp_load(struct sound *s)
{
    u32 i;
    s->dsp_dirty = 0;
    s->dsp_steps = 0;
    for (i = 0; i < 128; i++) {
        const u16 *w = &s->regs[(0x3400 + 16 * i) / 4];
        struct step *p = &s->steps[i];
        if (w[0] | w[1] | w[2] | w[3]) {
            s->dsp_steps = i + 1;
        }
        p->tra = w[0] >> 9 & 0x7f;
        p->twt = w[0] >> 8 & 1;
        p->twa = w[0] >> 1 & 0x7f;
        p->xsel = w[1] >> 15 & 1;
        p->ysel = w[1] >> 13 & 3;
        p->ira = w[1] >> 7 & 0x3f;
        p->iwt = w[1] >> 6 & 1;
        p->iwa = w[1] >> 1 & 0x1f;
        p->table = w[2] >> 15 & 1;
        p->mwt = w[2] >> 14 & 1;
        p->mrd = w[2] >> 13 & 1;
        p->ewt = w[2] >> 12 & 1;
        p->ewa = w[2] >> 8 & 15;
        p->adrl = w[2] >> 7 & 1;
        p->frcl = w[2] >> 6 & 1;
        p->shift = w[2] >> 4 & 3;
        p->yrl = w[2] >> 3 & 1;
        p->negb = w[2] >> 2 & 1;
        p->zero = w[2] >> 1 & 1;
        p->bsel = w[2] & 1;
        p->nofl = w[3] >> 15 & 1;
        p->masa = w[3] >> 9 & 0x3f;
        p->adreb = w[3] >> 8 & 1;
        p->nxadr = w[3] >> 7 & 1;
    }
}

static void dsp_run(struct sound *s, float *left, float *right)
{
    int outputs[16], acc = 0, frc = 0, yreg = 0, memval = 0;
    u32 adrs = 0, i, base = (reg(s, 0x2804) & 0xfff) << 11;
    u32 mask = (0x2000u << (reg(s, 0x2804) >> 13 & 3)) - 1;

    if (s->dsp_dirty) {
        dsp_load(s);
    }
    if (!s->dsp_steps) {
        memset(s->mixs, 0, sizeof(s->mixs));
        return;
    }
    memset(outputs, 0, sizeof(outputs));
    for (i = 0; i < s->dsp_steps; i++) {
        const struct step *p = &s->steps[i];
        int inputs = 0, temp, b, x, y, shifted;

        if (p->ira < 0x20) {
            inputs = s->mems[p->ira];
        } else if (p->ira < 0x30) {
            int m = s->mixs[p->ira - 0x20];
            m = m > 0x7ffff ? 0x7ffff : m < -0x80000 ? -0x80000 : m;
            inputs = m * 16;
        }
        if (p->iwt) {
            s->mems[p->iwa] = memval;
            if (p->ira == p->iwa) {
                inputs = memval;
            }
        }
        temp = s->temp[(p->tra + s->dec) & 127];
        b = p->zero ? 0 : p->bsel ? acc : temp;
        x = p->xsel ? inputs : temp;
        if (p->negb) {
            b = -b;
        }
        switch (p->ysel) {
        case 0: y = frc; break;
        case 1: y = (s16)s->regs[(0x3000 + 4 * i) / 4] >> 3; break;
        case 2: y = yreg >> 11 & 0x1fff; break;
        default: y = yreg >> 4 & 0xfff; break;
        }
        y = sign(y, 13);
        if (p->yrl) {
            yreg = inputs;
        }
        shifted = p->shift == 1 || p->shift == 2 ? acc * 2 : acc;
        if (p->shift < 2) {
            shifted = shifted > 0x7fffff ? 0x7fffff : shifted < -0x800000 ? -0x800000 : shifted;
        } else {
            shifted = sign(shifted, 24);
        }
        acc = sign((int)((s64)x * y >> 12) + b, 26);
        if (p->twt) {
            s->temp[(p->twa + s->dec) & 127] = shifted;
        }
        if (p->frcl) {
            frc = p->shift == 3 ? shifted & 0xfff : shifted >> 11 & 0x1fff;
        }
        if (p->mrd || p->mwt) {
            u32 a = s->regs[(0x3200 + 4 * p->masa) / 4];
            u16 *word;
            if (!p->table) {
                a += s->dec;
            }
            if (p->adreb) {
                a += adrs & 0xfff;
            }
            a = (a + p->nxadr) & (p->table ? 0xffff : mask);
            word = (u16 *)(s->memory + ((base + a * 2) & (ARAM_SIZE - 1)));
            if (p->mrd) {
                memval = p->nofl ? (int)(s16)*word * 256 : unpack(*word);
            }
            if (p->mwt) {
                *word = p->nofl ? (u16)(shifted >> 8) : pack(shifted);
            }
        }
        if (p->adrl) {
            adrs = (u32)(p->shift == 3 ? shifted >> 12 & 0xfff : inputs >> 16);
        }
        if (p->ewt) {
            outputs[p->ewa] += shifted >> 8;
        }
    }
    s->dec--;
    memset(s->mixs, 0, sizeof(s->mixs));
    for (i = 0; i < 16; i++) {
        u32 r = reg(s, 0x2000 + 4 * i);
        if (outputs[i] && (r & 0xf00)) {
            double l, rr, gain = send_gain(r >> 8 & 15) / 32768.0;
            pan(r & 31, &l, &rr);
            *left += (float)(outputs[i] * gain * l);
            *right += (float)(outputs[i] * gain * rr);
        }
    }
}

/* registers ----------------------------------------------------------------- */

static u32 interrupt_level(const struct sound *s)
{
    u32 on = s->pending & s->enabled, i, best = 0;
    for (i = 0; i < 11; i++) {
        if (on >> i & 1) {
            u32 bit = i > 7 ? 7 : i;
            u32 level = (reg(s, 0x28a8) >> bit & 1) | (reg(s, 0x28ac) >> bit & 1) << 1 |
                        (reg(s, 0x28b0) >> bit & 1) << 2;
            best = level > best ? level : best;
        }
    }
    return best;
}

static u32 reg_read(struct sound *s, u32 at)
{
    at &= 0x7ffc;
    if (at == 0x2810 || at == 0x2814) {
        struct voice *v = &s->voices[reg(s, 0x280c) >> 8 & 63];
        u32 value;
        if (at == 0x2814) {
            return (u32)v->position & 0xffff;
        }
        value = (u32)(v->looped << 15) | (u32)(v->on ? v->phase : RELEASE) << 13 |
                (v->on ? (u32)(v->level * 8.0) & 0x1fff : 0x1fff);
        v->looped = 0;
        return value;
    }
    switch (at) {
    case 0x2800:
        return (reg(s, at) & 0xff0f) | 0x10;
    case 0x2808:
        return 0x0900; /* no MIDI in, and room for MIDI out */
    case 0x2890: case 0x2894: case 0x2898:
        return (reg(s, at) & 0x700) | s->timers[(at - 0x2890) / 4];
    case 0x289c:
        return s->enabled;
    case 0x28a0: case 0x28b8:
        return s->pending;
    case 0x2d00:
        return interrupt_level(s);
    default:
        return s->regs[at / 4];
    }
}

static void arm_reset(struct sound *s);
static void sound_make(struct sound *s);

static void reg_write(struct sound *s, u32 at, u32 value, u32 size)
{
    u32 index;
    if (at & 2) {
        return; /* a register's upper half holds nothing */
    }
    if (size == 1) {
        u32 old = s->regs[(at & 0x7ffc) / 4];
        value = at & 1 ? (old & 0xff) | (value & 0xff) << 8 : (old & 0xff00) | (value & 0xff);
    }
    at &= 0x7ffc;
    index = at / 4;
    value &= 0xffff;
    if (at < 0x2000) {
        s->regs[index] = (u16)value;
        s->voices[at / 128].dirty = 1;
        if ((at & 127) == 0 && (value & 0x8000)) {
            voices_key(s);
        }
        return;
    }
    switch (at) {
    case 0x2890: case 0x2894: case 0x2898:
        s->timers[(at - 0x2890) / 4] = value & 0xff;
        break;
    case 0x289c:
        s->enabled = value & 0x7ff;
        break;
    case 0x28a0:
        s->pending |= value & 0x20;
        return;
    case 0x28a4:
        s->pending &= ~value;
        return;
    case 0x2c00:
        if ((value & 1) && s->arm.running) {
            s->arm.running = 0;
        } else if (!(value & 1) && !s->arm.running) {
            u32 i;
            s->regs[index] = (u16)value;
            arm_reset(s);
            /* the game gives its driver a while to start, by counting */
            for (i = 0; i < 4410; i++) {
                sound_make(s);
            }
            s->taken = s->made;
        }
        break;
    default:
        if (at >= 0x3400 && at < 0x3c00) {
            s->dsp_dirty = 1;
        }
        break;
    }
    s->regs[index] = (u16)value;
}

u32 sound_read(struct sound *s, u32 at, u32 size)
{
    u32 value;
    if (at >= 0x8000) {
        return 0;
    }
    sound_poll(s);
    value = at & 2 ? 0 : reg_read(s, at);
    return size == 1 ? (at & 1 ? value >> 8 : value) & 0xff : value;
}

void sound_write(struct sound *s, u32 at, u32 value, u32 size)
{
    if (at < 0x8000) {
        reg_write(s, at, value, size);
    }
}

/* the sound CPU, an ARM7DI ---------------------------------------------------- */

#define N_FLAG 0x80000000u
#define Z_FLAG 0x40000000u
#define C_FLAG 0x20000000u
#define V_FLAG 0x10000000u
#define I_FLAG 0x80u
#define F_FLAG 0x40u

static int mode_bank(u32 mode)
{
    switch (mode & 15) {
    case 1: return 1;
    case 2: return 2;
    case 3: return 3;
    case 7: return 4;
    case 11: return 5;
    default: return 0;
    }
}

static void arm_mode(struct arm *a, u32 cpsr)
{
    int from = mode_bank(a->cpsr), to = mode_bank(cpsr);
    if (from != to) {
        int first_from = from == 1 ? 0 : 5, first_to = to == 1 ? 0 : 5, i;
        /* only FIQ has its own r8 to r12 */
        for (i = first_from; i < 7; i++) {
            a->bank[from][i] = a->r[8 + i];
        }
        if (from == 1) {
            for (i = 0; i < 5; i++) {
                a->r[8 + i] = a->bank[0][i];
            }
        } else if (to == 1) {
            for (i = 0; i < 5; i++) {
                a->bank[0][i] = a->r[8 + i];
            }
        }
        for (i = first_to; i < 7; i++) {
            a->r[8 + i] = a->bank[to][i];
        }
    }
    a->cpsr = cpsr;
}

static void arm_reset(struct sound *s)
{
    struct arm *a = &s->arm;
    memset(a, 0, sizeof(*a));
    a->cpsr = 0x13 | I_FLAG | F_FLAG;
    a->running = 1;
}

static u32 arm_load(struct sound *s, u32 at, int byte)
{
    at &= 0xffffff;
    if (at < 0x800000) {
        at &= ARAM_SIZE - 1;
        if (byte) {
            return s->memory[at];
        } else {
            u32 word = *(u32 *)(s->memory + (at & ~3u)), turn = (at & 3) * 8;
            return turn ? word >> turn | word << (32 - turn) : word;
        }
    }
    at &= 0x7fff;
    if (byte) {
        u32 value = at & 2 ? 0 : reg_read(s, at);
        return (at & 1 ? value >> 8 : value) & 0xff;
    }
    return reg_read(s, at);
}

static void arm_store(struct sound *s, u32 at, u32 value, int byte)
{
    at &= 0xffffff;
    if (at < 0x800000) {
        at &= ARAM_SIZE - 1;
        if (byte) {
            s->memory[at] = (u8)value;
        } else {
            *(u32 *)(s->memory + (at & ~3u)) = value;
        }
        return;
    }
    reg_write(s, at & (byte ? 0x7fff : 0x7ffc), value, byte ? 1 : 4);
}

static int arm_passes(u32 f, u32 cond)
{
    int n = (f & N_FLAG) != 0, z = (f & Z_FLAG) != 0, c = (f & C_FLAG) != 0, v = (f & V_FLAG) != 0;
    switch (cond) {
    case 0: return z;
    case 1: return !z;
    case 2: return c;
    case 3: return !c;
    case 4: return n;
    case 5: return !n;
    case 6: return v;
    case 7: return !v;
    case 8: return c && !z;
    case 9: return !c || z;
    case 10: return n == v;
    case 11: return n != v;
    case 12: return !z && n == v;
    case 13: return z || n != v;
    case 14: return 1;
    default: return 0;
    }
}

/* a shifted operand. *carry takes the last bit shifted out */
static u32 arm_shift(const struct arm *a, u32 op, u32 *carry)
{
    u32 value = a->r[op & 15], type = op >> 5 & 3, by, zero = 0;
    if (op & 0x10) {
        by = a->r[op >> 8 & 15] & 0xff;
        if ((op & 15) == 15) {
            value += 4;
        }
        if (!by) {
            return value;
        }
    } else {
        by = op >> 7 & 31;
        zero = !by;
    }
    switch (type) {
    case 0:
        if (zero) {
            return value;
        }
        *carry = by > 32 ? 0 : value >> (32 - by) & 1;
        return by > 31 ? 0 : value << by;
    case 1:
        if (zero) {
            by = 32;
        }
        *carry = by > 32 ? 0 : value >> (by - 1) & 1;
        return by > 31 ? 0 : value >> by;
    case 2:
        if (zero || by > 31) {
            *carry = value >> 31;
            return (u32)((s32)value >> 31);
        }
        *carry = value >> (by - 1) & 1;
        return (u32)((s32)value >> by);
    default:
        if (zero) { /* RRX */
            u32 out = value >> 1 | (a->cpsr & C_FLAG ? 0x80000000u : 0);
            *carry = value & 1;
            return out;
        }
        by &= 31;
        if (by) {
            value = value >> by | value << (32 - by);
        }
        *carry = value >> 31;
        return value;
    }
}

static void arm_step(struct sound *s)
{
    struct arm *a = &s->arm;
    u32 *r = a->r, op, at;

    if ((s->pending & s->enabled) && !(a->cpsr & F_FLAG)) {
        u32 was = a->cpsr, next = r[15] + 4;
        arm_mode(a, (was & 0xffffff00u) | 0x11 | I_FLAG | F_FLAG);
        a->spsr[1] = was;
        r[14] = next;
        r[15] = 0x1c;
    }
    at = r[15];
    op = *(u32 *)(s->memory + (at & (ARAM_SIZE - 1) & ~3u));
    r[15] = at + 8; /* what the instruction reads as its own place */
    a->count++;
    if (!arm_passes(a->cpsr, op >> 28)) {
        r[15] = at + 4;
        return;
    }
#define NEXT (r[15] = at + 4)
    switch (op >> 25 & 7) {
    case 0:
    case 1:
        if ((op & 0x0fc000f0u) == 0x90) { /* MUL, MLA */
            u32 d = op >> 16 & 15, v = r[op & 15] * r[op >> 8 & 15];
            if (op & 0x200000) {
                v += r[op >> 12 & 15];
            }
            r[d] = v;
            if (op & 0x100000) {
                a->cpsr = (a->cpsr & ~(N_FLAG | Z_FLAG)) | (v & N_FLAG) | (v ? 0 : Z_FLAG);
            }
            NEXT;
            return;
        }
        if ((op & 0x0fb00ff0u) == 0x01000090u) { /* SWP */
            u32 where = r[op >> 16 & 15], v = arm_load(s, where, op >> 22 & 1);
            arm_store(s, where, r[op & 15], op >> 22 & 1);
            r[op >> 12 & 15] = v;
            NEXT;
            return;
        }
        if ((op & 0x0fbf0fffu) == 0x010f0000u) { /* MRS */
            r[op >> 12 & 15] = op & 0x400000 ? a->spsr[mode_bank(a->cpsr)] : a->cpsr;
            NEXT;
            return;
        }
        if ((op & 0x0db0f000u) == 0x0120f000u) { /* MSR */
            u32 v, mask = 0;
            if (op & 0x2000000) {
                u32 turn = (op >> 8 & 15) * 2;
                v = op & 0xff;
                v = turn ? v >> turn | v << (32 - turn) : v;
            } else {
                v = r[op & 15];
            }
            mask |= op & 0x80000 ? 0xff000000u : 0;
            mask |= op & 0x10000 ? 0xffu : 0;
            if (op & 0x400000) {
                u32 *to = &a->spsr[mode_bank(a->cpsr)];
                *to = (*to & ~mask) | (v & mask);
            } else {
                if ((a->cpsr & 15) == 0) {
                    mask &= 0xff000000u;
                }
                arm_mode(a, (a->cpsr & ~mask) | (v & mask));
            }
            NEXT;
            return;
        }
        {
            u32 carry = (a->cpsr & C_FLAG) != 0, c_in = carry, x, y, v, d = op >> 12 & 15;
            u32 flags = a->cpsr, overflow = (flags & V_FLAG) != 0, code = op >> 21 & 15;
            u64 wide;
            if (op & 0x2000000) {
                u32 turn = (op >> 8 & 15) * 2;
                y = op & 0xff;
                if (turn) {
                    y = y >> turn | y << (32 - turn);
                    carry = y >> 31;
                }
            } else {
                y = arm_shift(a, op, &carry);
            }
            x = r[op >> 16 & 15];
            if ((op >> 16 & 15) == 15 && (op & 0x2000010) == 0x10) {
                x += 4;
            }
#define ADD(p, q, c)                                                          \
    (wide = (u64)(u32)(p) + (u32)(q) + (c), v = (u32)wide,                     \
     carry = (u32)(wide >> 32), overflow = (~((p) ^ (q)) & ((p) ^ v)) >> 31)
            switch (code) {
            case 0: case 8: v = x & y; break;
            case 1: case 9: v = x ^ y; break;
            case 2: case 10: ADD(x, ~y, 1); break;
            case 3: ADD(y, ~x, 1); break;
            case 4: case 11: ADD(x, y, 0); break;
            case 5: ADD(x, y, c_in); break;
            case 6: ADD(x, ~y, c_in); break;
            case 7: ADD(y, ~x, c_in); break;
            case 12: v = x | y; break;
            case 13: v = y; break;
            case 14: v = x & ~y; break;
            default: v = ~y; break;
            }
            NEXT;
            if (op & 0x100000) {
                if (d == 15 && !(code >= 8 && code <= 11)) {
                    arm_mode(a, a->spsr[mode_bank(a->cpsr)]);
                } else {
                    a->cpsr = (flags & 0x0fffffffu) | (v & N_FLAG) | (v ? 0 : Z_FLAG) |
                              (carry ? C_FLAG : 0) | (overflow ? V_FLAG : 0);
                }
            }
            if (code < 8 || code > 11) {
                r[d] = d == 15 ? v & ~3u : v;
            }
            return;
        }
    case 2:
    case 3: { /* LDR, STR */
        u32 n = op >> 16 & 15, d = op >> 12 & 15, by, where, base = r[n], carry = 0;
        by = op & 0x2000000 ? arm_shift(a, op & ~0x10u, &carry) : op & 0xfff;
        by = op & 0x800000 ? by : (u32)-(s32)by;
        where = op & 0x1000000 ? base + by : base;
        if (op & 0x100000) {
            u32 v = arm_load(s, where, op >> 22 & 1);
            NEXT;
            if (!(op & 0x1000000) || (op & 0x200000)) {
                r[n] = base + by;
            }
            r[d] = d == 15 ? v & ~3u : v;
        } else {
            arm_store(s, where, d == 15 ? r[15] + 4 : r[d], op >> 22 & 1);
            NEXT;
            if (!(op & 0x1000000) || (op & 0x200000)) {
                r[n] = base + by;
            }
        }
        return;
    }
    case 4: { /* LDM, STM */
        u32 n = op >> 16 & 15, base = r[n], count = 0, where, i, list = op & 0xffff, end;
        int user = 0;
        u32 mode = a->cpsr;
        for (i = 0; i < 16; i++) {
            count += list >> i & 1;
        }
        if (op & 0x800000) {
            where = op & 0x1000000 ? base + 4 : base;
            end = base + count * 4;
        } else {
            where = op & 0x1000000 ? base - count * 4 : base - count * 4 + 4;
            end = base - count * 4;
        }
        if ((op & 0x400000) && !((op & 0x100000) && (list & 0x8000))) {
            user = 1; /* the user mode's registers */
            arm_mode(a, (a->cpsr & ~31u) | 0x1f);
        }
        if (op & 0x100000) {
            NEXT;
            if (op & 0x200000) {
                r[n] = end;
            }
            for (i = 0; i < 16; i++) {
                if (list >> i & 1) {
                    r[i] = arm_load(s, where & ~3u, 0);
                    where += 4;
                }
            }
            if (user) {
                arm_mode(a, mode);
            } else if (list & 0x8000) {
                r[15] &= ~3u;
                if (op & 0x400000) {
                    u32 pc = r[15];
                    arm_mode(a, a->spsr[mode_bank(a->cpsr)]);
                    r[15] = pc;
                }
            }
        } else {
            for (i = 0; i < 16; i++) {
                if (list >> i & 1) {
                    arm_store(s, where & ~3u, i == 15 ? r[15] + 4 : r[i], 0);
                    where += 4;
                }
            }
            if (user) {
                arm_mode(a, mode);
            }
            NEXT;
            if (op & 0x200000) {
                r[n] = end;
            }
        }
        return;
    }
    case 5: /* B, BL */
        if (op & 0x1000000) {
            r[14] = at + 4;
        }
        r[15] = at + 8 + (u32)((s32)(op << 8) >> 6);
        return;
    default: { /* SWI, and what this CPU hasn't got */
        u32 was = a->cpsr, swi = (op >> 24 & 15) == 15;
        arm_mode(a, (was & 0xffffff00u) | (swi ? 0x13 : 0x1b) | I_FLAG | (was & F_FLAG));
        a->spsr[swi ? 3 : 5] = was;
        r[14] = at + 4;
        r[15] = swi ? 8 : 4;
        return;
    }
    }
}

/* music and voices ------------------------------------------------------------- */

static u32 big16(const u8 *at)
{
    return (u32)at[0] << 8 | at[1];
}

static u32 big32(const u8 *at)
{
    return big16(at) << 16 | big16(at + 2);
}

static int stream_open(struct stream *t, const u8 *data, u32 size)
{
    double f, z, a, b, c;
    memset(t, 0, sizeof(*t));
    if (size < 32 || big16(data) != 0x8000 || data[4] != 3 || data[6] != 4 || data[5] != 18 ||
        data[7] < 1 || data[7] > 2) {
        return 0;
    }
    t->first = t->at = big16(data + 2) + 4;
    t->block = data[5];
    t->channels = data[7];
    t->rate = big32(data + 8);
    t->samples = big32(data + 12);
    if (t->first >= size || t->rate <= 0) {
        return 0;
    }
    if (t->first >= 0x34 && big16(data + 0x16) != 0) {
        t->loop_start = big32(data + 0x1c);
        t->loop_end = big32(data + 0x24);
        t->loops = t->loop_end > t->loop_start;
    }
    f = big16(data + 16);
    z = cos(2.0 * PI * f / t->rate);
    a = sqrt(2.0) - z;
    b = sqrt(2.0) - 1.0;
    c = (a - sqrt((a + b) * (a - b))) / b;
    t->c1 = (int)floor(c * 8192.0);
    t->c2 = (int)floor(c * c * -4096.0);
    t->size = size;
    t->gain = 1;
    return 1;
}

/* decode the next block of each channel. returns 0 at the end */
static int stream_block(struct stream *t)
{
    static const int code[16] = {0, 1, 2, 3, 4, 5, 6, 7, -8, -7, -6, -5, -4, -3, -2, -1};
    u32 c, i;
    if (t->at + t->block * t->channels > t->size) {
        return 0;
    }
    for (c = 0; c < t->channels; c++) {
        const u8 *b = t->data + t->at;
        int scale = (int)big16(b), s1 = t->s1[c], s2 = t->s2[c];
        if (scale & 0x8000) {
            return 0;
        }
        scale++;
        for (i = 0; i < 32; i++) {
            int d = code[b[2 + i / 2] >> (i & 1 ? 0 : 4) & 15];
            int x = clamp16(d * scale + ((t->c1 * s1 + t->c2 * s2) >> 12));
            t->out[c][i] = (s16)x;
            s2 = s1;
            s1 = x;
        }
        t->s1[c] = s1;
        t->s2[c] = s2;
        t->at += t->block;
    }
    t->out_at = 0;
    t->out_count = 32;
    return 1;
}

static int stream_next(struct stream *t, s16 *out)
{
    if (t->loops && t->played == t->loop_end) {
        /* go back to the loop's first block, then to its sample there */
        u32 block = t->loop_start / 32;
        t->at = t->first + block * t->block * t->channels;
        t->played = t->loop_start;
        if (!stream_block(t)) {
            return 0;
        }
        t->out_at = t->loop_start % 32;
    }
    if (!t->loops && t->played >= t->samples) {
        return 0;
    }
    if (t->out_at == t->out_count && !stream_block(t)) {
        return 0;
    }
    out[0] = t->out[0][t->out_at];
    out[1] = t->out[t->channels - 1][t->out_at];
    t->out_at++;
    t->played++;
    return 1;
}

static void stream_mix(struct sound *s, struct stream *t, float *left, float *right)
{
    float gain = t->gain * s->stream_volume / 32768.0f, part;
    if (!t->on || t->paused) {
        return;
    }
    part = (float)t->part;
    *left += (t->now[0] + (t->next[0] - t->now[0]) * part) * gain;
    *right += (t->now[1] + (t->next[1] - t->now[1]) * part) * gain;
    t->part += t->rate / RATE;
    while (t->part >= 1) {
        t->part -= 1;
        t->now[0] = t->next[0];
        t->now[1] = t->next[1];
        if (!stream_next(t, t->next)) {
            t->on = 0;
            t->ended = 1;
            return;
        }
    }
}

/* play an ADX file on a stream, in place of what it plays. returns whether it
 * is one */
API int sound_stream_start(struct sound *s, u32 which, const u8 *data, u32 size)
{
    struct stream *t = &s->streams[which % STREAMS];
    float gain = t->gain;
    free(t->data);
    if (!stream_open(t, data, size)) {
        memset(t, 0, sizeof(*t));
        t->gain = gain;
        t->ended = 1;
        return 0;
    }
    t->gain = gain;
    t->data = malloc(size);
    if (!t->data) {
        t->ended = 1;
        return 0;
    }
    memcpy(t->data, data, size);
    if (stream_next(t, t->now) && stream_next(t, t->next)) {
        t->on = 1;
    } else {
        t->ended = 1;
    }
    return 1;
}

API void sound_stream_stop(struct sound *s, u32 which)
{
    struct stream *t = &s->streams[which % STREAMS];
    t->on = t->ended = 0;
}

/* 0 stopped, 1 playing, 2 played to its end */
API int sound_stream_state(const struct sound *s, u32 which)
{
    const struct stream *t = &s->streams[which % STREAMS];
    return t->on ? 1 : t->ended ? 2 : 0;
}

API u32 sound_stream_time(const struct sound *s, u32 which)
{
    return s->streams[which % STREAMS].played;
}

/* a stream's volume in tenths of a decibel, in the steps the game's library
 * hands to its driver */
API void sound_stream_volume(struct sound *s, u32 which, int volume)
{
    int fall = volume >= 0 ? 0 : volume <= -999 ? 255 : (volume * 255 - 128) / -999;
    int port = fall * 10 / 18 > 127 ? 127 : fall * 10 / 18;
    s->streams[which % STREAMS].gain = volume <= -960 ? 0 : (float)decibels(-0.375 * 2 * port);
}

API void sound_stream_pause(struct sound *s, u32 which, int paused)
{
    s->streams[which % STREAMS].paused = paused;
}

/* decode an ADX file whole, once through. returns its samples to a channel,
 * and its channels and rate. out may be null, to ask */
API u32 adx_decode(const u8 *data, u32 size, s16 *out, u32 most, u32 *channels, u32 *rate)
{
    struct stream t;
    s16 x[2];
    u32 n = 0;
    if (!stream_open(&t, data, size)) {
        return 0;
    }
    *channels = t.channels;
    *rate = (u32)t.rate;
    if (!out) {
        return t.samples;
    }
    t.data = (u8 *)data;
    t.loops = 0;
    while (n < most && stream_next(&t, x)) {
        out[n * t.channels] = x[0];
        if (t.channels == 2) {
            out[n * 2 + 1] = x[1];
        }
        n++;
    }
    return n;
}

/* the whole chip ----------------------------------------------------------------- */

/* make a sample */
static void sound_make(struct sound *s)
{
    float left = 0, right = 0, chip;
    s16 *out = &s->buffer[(s->made & (BUFFER - 1)) * 2];
    u32 i;

    if (s->arm.running) {
        for (i = 0; i < ARM_PER_SAMPLE; i++) {
            arm_step(s);
        }
    }
    s->clock++;
    for (i = 0; i < 3; i++) {
        u32 each = 1u << (reg(s, 0x2890 + 4 * i) >> 8 & 7);
        if (!(s->clock & (each - 1)) && ++s->timers[i] > 0xff) {
            s->timers[i] = 0;
            s->pending |= 0x40u << i;
        }
    }
    s->pending |= 0x400;
    for (i = 0; i < VOICES; i++) {
        if (s->voices[i].on) {
            voice_mix(s, i, &left, &right);
        }
    }
    dsp_run(s, &left, &right);
    chip = s->volume * (float)send_gain(reg(s, 0x2800) & 15);
    left *= chip;
    right *= chip;
    for (i = 0; i < STREAMS; i++) {
        stream_mix(s, &s->streams[i], &left, &right);
    }
    out[0] = (s16)clamp16((int)(left * 32767.0f));
    out[1] = (s16)clamp16((int)(right * 32767.0f));
    s->made++;
    if (s->made - s->taken > BUFFER) {
        s->taken = s->made - BUFFER;
    }
}

void sound_poll(struct sound *s)
{
    if (!s->arm.running) {
        return;
    }
    s->poll += ARM_PER_POLL;
    if (s->poll >= ARM_PER_SAMPLE) {
        s->poll = 0;
        sound_make(s);
    }
}

/* let count samples of time pass, and take them, as left and right. what the
 * game waited for in between is part of them */
API void sound_run(struct sound *s, u32 count, s16 *out)
{
    u32 i;
    if (s->made - s->taken > count + 2048) {
        s->taken = s->made - count; /* a load's long wait isn't heard */
    }
    while (s->made - s->taken < count) {
        sound_make(s);
    }
    for (i = 0; i < count; i++) {
        const s16 *from = &s->buffer[((s->taken + i) & (BUFFER - 1)) * 2];
        out[i * 2] = from[0];
        out[i * 2 + 1] = from[1];
    }
    s->taken += count;
}

API void sound_volumes(struct sound *s, float chip, float streams)
{
    s->volume = chip;
    s->stream_volume = streams;
}

/* what tests ask: 0 the sound CPU's instructions, 1 voices on, 2 the DSP's
 * steps, 16 to 31 the CPU's registers, 32 its state, 33 the interrupts it takes
 * and 34 those that wait, and from 0x10000 the chip's registers */
API u32 sound_stat(const struct sound *s, u32 which)
{
    u32 i, n = 0;
    if (which >= 0x10000) {
        return s->regs[(which & 0x7ffc) / 4];
    }
    if (which >= 16 && which < 32) {
        return s->arm.r[which - 16];
    }
    switch (which) {
    case 0: return (u32)s->arm.count;
    case 1:
        for (i = 0; i < VOICES; i++) {
            n += s->voices[i].on != 0;
        }
        return n;
    case 2: return s->dsp_steps;
    case 32: return s->arm.cpsr;
    case 33: return s->enabled;
    case 34: return s->pending;
    default: return 0;
    }
}

struct sound *sound_create(u8 *memory)
{
    struct sound *s = calloc(1, sizeof(struct sound));
    u32 i;
    if (!s) {
        return NULL;
    }
    s->buffer = calloc(BUFFER, 4);
    if (!s->buffer) {
        free(s);
        return NULL;
    }
    s->memory = memory;
    s->volume = s->stream_volume = 1;
    s->regs[0x2c00 / 4] = 1;
    for (i = 0; i < (int)LEVELS + 2; i++) {
        s->gains[i] = (float)decibels(-(double)i * 3.0 / 32.0);
    }
    for (i = 0; i < VOICES; i++) {
        s->voices[i].phase = RELEASE;
        s->voices[i].level = LEVELS - 1;
    }
    for (i = 0; i < STREAMS; i++) {
        s->streams[i].gain = 1;
    }
    return s;
}

void sound_destroy(struct sound *s)
{
    u32 i;
    if (s) {
        for (i = 0; i < STREAMS; i++) {
            free(s->streams[i].data);
        }
        free(s->buffer);
        free(s);
    }
}
