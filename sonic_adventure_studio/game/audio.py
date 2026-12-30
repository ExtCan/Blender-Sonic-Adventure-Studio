# SPDX-License-Identifier: GPL-3.0-or-later
"""The game's sound: its driver on the emulated sound chip, and its music and voices.

The game's sound library talks to its driver, both the disc's own, and
sound.c is the chip that plays. The library that streams music and voices
from the disc is served here: it names an ADX file, which sound.c decodes and
mixes with the rest.
"""

import ctypes as ct
import struct

import numpy as np

RATE = 44100
STEP = RATE // 60
MUSIC, VOICE = 0, 1
STOPPED, PLAYING, ENDED = 0, 3, 5  # ADXT_STAT_, by sound_stream_state's 0, 1 and 2
#: how far ahead of the device the game's sound is kept, in samples: about 50 ms
AHEAD = 2200

#: the streaming library's calls, by the method that serves each
SERVED = {
    "ADXT_Create": "_create", "ADXT_Destroy": "_stop", "ADXT_StartFname": "_start_file", "ADXT_StartAfs": "_start_voice",
    "ADXT_Stop": "_stop", "ADXT_GetStat": "_state", "ADXT_GetTime": "_time", "ADXT_SetOutVol": "_volume",
    "ADXF_LoadPartition": "_partition", "ADXT_Pause": "_pause",
}


class Audio:
    def __init__(self, machine, read_voice=None):
        """read_voice(archive, number) gives a file of an AFS archive on the disc, or None."""
        self.m, self.lib, self.chip = machine, machine.lib, machine.s.sound
        self.read_voice = read_voice
        self.archive = "EVENT_ADX.AFS"
        self.handles = {}
        self.names = [None, None]  # what each stream last played
        self.output = None
        self.pace = 1.0  # of the game's steps against the clock
        self.kept = None  # samples of each step while someone wants them
        self.started = []  # (stream, name) begun since someone last looked
        self._room = np.zeros((8192, 2), np.int16)
        for name, method in SERVED.items():
            if name in machine:
                machine.hook_host(machine[name], getattr(self, method))

    # the streaming library
    def _create(self, _c):
        which = MUSIC if self.m.s.r[4] > 1 else VOICE
        handle = self.m.reserve(16)
        self.handles[handle] = which
        return handle

    def _which(self):
        return self.handles.get(self.m.s.r[4], MUSIC)

    def play(self, which, data, name):
        data = data or b""
        self.names[which] = name if data else None
        self.started.append((which, name))
        return self.lib.sound_stream_start(self.chip, which, data, len(data))

    def _start_file(self, _c):
        name = self.m.text(self.m.s.r[5]).upper()
        self.play(self._which(), self.m.read_file(name), name)
        return 0

    def _start_voice(self, _c):
        number = self.m.s.r[6]
        self.play(self._which(), self.read_voice(self.archive, number) if self.read_voice else None, number)
        return 0

    def _partition(self, _c):
        self.archive = self.m.text(self.m.s.r[5]).upper()
        return 0

    def _stop(self, _c):
        self.lib.sound_stream_stop(self.chip, self._which())
        return 0

    def _state(self, _c):
        return (STOPPED, PLAYING, ENDED)[self.lib.sound_stream_state(self.chip, self._which())]

    def _time(self, _c):
        r = self.m.s.r
        self.m.put("I", r[5], self.lib.sound_stream_time(self.chip, self._which()))
        self.m.put("I", r[6], RATE)
        return 0

    def _volume(self, _c):
        self.lib.sound_stream_volume(self.chip, self._which(), struct.unpack("<i", struct.pack("<I", self.m.s.r[5]))[0])
        return 0

    def _pause(self, _c):
        self.lib.sound_stream_pause(self.chip, self._which(), self.m.s.r[5])
        return 0

    # the host's
    def volumes(self, effects, streams):
        self.lib.sound_volumes(self.chip, effects, streams)

    def open(self):
        """Play what the game sounds like from now on. Returns whether there is a device to play it on."""
        if self.output is None:
            self.output = self.lib.output_open()
        return bool(self.output)

    def close(self):
        if self.output:
            self.lib.output_close(self.output)
        self.output = None

    def keep(self, on):
        """Keep each step's samples in kept, or stop."""
        self.kept = [] if on else None

    def step(self):
        """Let a step's time pass for the sound chip. Returns its samples, int16 [n, 2]."""
        n = max(1, min(len(self._room) - 24, int(round(STEP / self.pace))))
        if self.output:
            # the device's clock isn't the host's: make a little more or less
            n += max(-24, min(24, (AHEAD - self.lib.output_waiting(self.output)) // 16))
        out = self._room[:n]
        self.lib.sound_run(self.chip, n, out.ctypes.data)
        if self.output:
            self.lib.output_put(self.output, out.ctypes.data, n)
        if self.kept is not None:
            self.kept.append(out.copy())
        return out


def decode(lib, data):
    """(samples int16 [n, channels], rate) of an ADX file, once through, or None."""
    channels, rate = ct.c_uint32(), ct.c_uint32()
    n = lib.adx_decode(data, len(data), None, 0, ct.byref(channels), ct.byref(rate))
    if not n:
        return None
    out = np.zeros((n, channels.value), np.int16)
    n = lib.adx_decode(data, len(data), out.ctypes.data, n, ct.byref(channels), ct.byref(rate))
    return out[:n], rate.value
