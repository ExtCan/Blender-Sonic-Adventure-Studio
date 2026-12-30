/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * What the parts of the console share: sh4.c is its CPU, tiles.c takes what is
 * sent to the video chip, and sound.c is the sound chip and its CPU. */
#ifndef SAS_CONSOLE_H
#define SAS_CONSOLE_H
#include <stdint.h>

#ifdef _WIN32
#define API __declspec(dllexport)
#else
#define API __attribute__((visibility("default")))
#endif

typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
typedef uint64_t u64;
typedef int8_t s8;
typedef int16_t s16;
typedef int32_t s32;
typedef int64_t s64;

#define ARAM_SIZE 0x200000u

/* the video chip's five lists: opaque, opaque modifiers, translucent,
 * translucent modifiers and punch-through. the game's library writes each as
 * memory, from LIST_SIZE times its number on, and may write a header after its
 * vertices */
#define LISTS 5
#define LIST_SIZE 0x100000u
#define LIST_SLOTS (LIST_SIZE / 32)

struct tiles {
    u32 mark; /* which drawing function runs, as the host's hook says */
    u32 sent; /* packets of 32 bytes since the lists were last emptied */
    u32 end[LISTS]; /* each list's bytes */
    u32 order[LISTS * LIST_SLOTS]; /* each packet's place among all */
    u32 marks[LISTS * LIST_SLOTS];
    u32 words[LISTS * LIST_SLOTS][8];
};

void tiles_send(struct tiles *t, u32 at, const u32 *words);

struct sound;
struct sound *sound_create(u8 *memory);
void sound_destroy(struct sound *s);
u32 sound_read(struct sound *s, u32 at, u32 size);
void sound_write(struct sound *s, u32 at, u32 value, u32 size);
/* the game reads or writes sound memory: run the sound CPU on a little */
void sound_poll(struct sound *s);

#endif
