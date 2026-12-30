/* SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Plays samples through the system's default sound device, from a ring the
 * host fills. Windows only: elsewhere it says there is no device. */
#include <stdlib.h>
#include <string.h>

#include "console.h"

#define RING 32768u /* samples, a power of two */

#ifdef _WIN32
#define COBJMACROS
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <mmdeviceapi.h>
#include <audioclient.h>

/* the C headers only declare these */
static const GUID DEVICES = {0xbcde0395, 0xe52f, 0x467c, {0x8e, 0x3d, 0xc4, 0x57, 0x92, 0x91, 0x69, 0x2e}};
static const GUID DEVICES_IID = {0xa95664d2, 0x9614, 0x4f35, {0xa7, 0x46, 0xde, 0x8d, 0xb6, 0x36, 0x17, 0xe6}};
static const GUID CLIENT_IID = {0x1cb9ad4c, 0xdbfa, 0x4c32, {0xb1, 0x78, 0xc2, 0xf5, 0x68, 0xa7, 0x03, 0xb2}};
static const GUID RENDER_IID = {0xf294acfc, 0x3146, 0x4483, {0xa7, 0xbf, 0xad, 0xdc, 0xa7, 0xc2, 0x60, 0xe2}};

struct output {
    s16 ring[RING * 2];
    volatile LONG put, taken;
    volatile LONG stop, failed, late;
    HANDLE thread, ready;
    float last[2];
};

/* the device's thread: hand over what is there, and fade out where nothing
 * is */
static DWORD WINAPI output_run(void *given)
{
    struct output *o = given;
    IMMDeviceEnumerator *devices = NULL;
    IMMDevice *device = NULL;
    IAudioClient *client = NULL;
    IAudioRenderClient *render = NULL;
    HANDLE event = CreateEventW(NULL, FALSE, FALSE, NULL);
    WAVEFORMATEX format = {WAVE_FORMAT_PCM, 2, 44100, 44100 * 4, 4, 16, 0};
    UINT32 room = 0, used;
    BYTE *to;
    int com = SUCCEEDED(CoInitializeEx(NULL, COINIT_MULTITHREADED)), begun = 0;
    /* have Windows convert to what the device takes */
    DWORD flags = AUDCLNT_STREAMFLAGS_EVENTCALLBACK | 0x80000000u | 0x08000000u;

    if (!event ||
        FAILED(CoCreateInstance(&DEVICES, NULL, CLSCTX_ALL, &DEVICES_IID,
                                (void **)&devices)) ||
        FAILED(IMMDeviceEnumerator_GetDefaultAudioEndpoint(devices, eRender, eConsole, &device)) ||
        FAILED(IMMDevice_Activate(device, &CLIENT_IID, CLSCTX_ALL, NULL, (void **)&client)) ||
        FAILED(IAudioClient_Initialize(client, AUDCLNT_SHAREMODE_SHARED, flags, 300000, 0, &format, NULL)) ||
        FAILED(IAudioClient_SetEventHandle(client, event)) ||
        FAILED(IAudioClient_GetBufferSize(client, &room)) ||
        FAILED(IAudioClient_GetService(client, &RENDER_IID, (void **)&render)) ||
        FAILED(IAudioClient_Start(client))) {
        InterlockedExchange(&o->failed, 1);
        SetEvent(o->ready);
        goto end;
    }
    SetEvent(o->ready);
    while (!o->stop) {
        u32 count, i;
        if (WaitForSingleObject(event, 500) != WAIT_OBJECT_0) {
            continue;
        }
        if (FAILED(IAudioClient_GetCurrentPadding(client, &used))) {
            InterlockedExchange(&o->failed, 1); /* the device went away */
            break;
        }
        count = room - used;
        if (!count || FAILED(IAudioRenderClient_GetBuffer(render, count, &to))) {
            continue;
        }
        for (i = 0; i < count; i++) {
            s16 *out = (s16 *)to + i * 2;
            if ((u32)(o->put - o->taken) > 0) {
                const s16 *from = &o->ring[((u32)o->taken & (RING - 1)) * 2];
                out[0] = from[0];
                out[1] = from[1];
                o->last[0] = from[0];
                o->last[1] = from[1];
                InterlockedIncrement(&o->taken);
                begun = 1;
            } else {
                o->last[0] *= 0.995f;
                o->last[1] *= 0.995f;
                out[0] = (s16)o->last[0];
                out[1] = (s16)o->last[1];
                if (begun) {
                    InterlockedIncrement(&o->late);
                }
            }
        }
        IAudioRenderClient_ReleaseBuffer(render, count, 0);
    }
    IAudioClient_Stop(client);
end:
    if (render) {
        IAudioRenderClient_Release(render);
    }
    if (client) {
        IAudioClient_Release(client);
    }
    if (device) {
        IMMDevice_Release(device);
    }
    if (devices) {
        IMMDeviceEnumerator_Release(devices);
    }
    if (event) {
        CloseHandle(event);
    }
    if (com) {
        CoUninitialize();
    }
    return 0;
}

API void output_close(struct output *o)
{
    if (o) {
        if (o->thread) {
            InterlockedExchange(&o->stop, 1);
            WaitForSingleObject(o->thread, INFINITE);
            CloseHandle(o->thread);
        }
        if (o->ready) {
            CloseHandle(o->ready);
        }
        free(o);
    }
}

/* returns null where there is no device to play on */
API struct output *output_open(void)
{
    struct output *o = calloc(1, sizeof(struct output));
    if (!o) {
        return NULL;
    }
    o->ready = CreateEventW(NULL, TRUE, FALSE, NULL);
    o->thread = o->ready ? CreateThread(NULL, 0, output_run, o, 0, NULL) : NULL;
    if (!o->thread) {
        output_close(o);
        return NULL;
    }
    WaitForSingleObject(o->ready, 5000);
    if (o->failed) {
        output_close(o);
        return NULL;
    }
    return o;
}

API void output_put(struct output *o, const s16 *samples, u32 count)
{
    u32 i;
    for (i = 0; i < count && (u32)(o->put - o->taken) < RING; i++) {
        memcpy(&o->ring[((u32)o->put & (RING - 1)) * 2], samples + i * 2, 4);
        InterlockedIncrement(&o->put);
    }
}

/* how many samples wait to be played */
API int output_waiting(const struct output *o)
{
    return (int)(o->put - o->taken);
}

/* how many samples the device wanted and didn't get */
API int output_late(const struct output *o)
{
    return (int)o->late;
}
#else
struct output;
API void output_close(struct output *o) { (void)o; }
API struct output *output_open(void) { return NULL; }
API void output_put(struct output *o, const s16 *samples, u32 count)
{
    (void)o; (void)samples; (void)count;
}
API int output_waiting(const struct output *o) { (void)o; return 0; }
API int output_late(const struct output *o) { (void)o; return 0; }
#endif
