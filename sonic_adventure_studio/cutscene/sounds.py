# SPDX-License-Identifier: GPL-3.0-or-later
"""The disc's voices, music and sound effects as sounds in Blender, and mouths that fit a voice.

Voices and music are files of the disc. Sound effects the game itself plays,
on its own sound driver, while SAS records.
"""

import os
import tempfile
import wave

import bpy
import numpy as np

from ..core import compat, sa1
from ..disc import mouth
from ..game import audio, cpu, event, level

MADE = "sas_disc_sound"  # on a sound: what of the disc it is
KINDS = ('VOICE', 'SOUND', 'SOUND_START', 'MUSIC')
CHANNELS = {'MUSIC': 1, 'VOICE': 2, 'SOUND': 3, 'SOUND_START': 4}
STEP = 1.0 / sa1.EVENT_STEPS_PER_SECOND
#: an effect is over once it has been quieter than this for so long
QUIET, REST = 24, 0.3
LONGEST_EFFECT = 5.0
#: steps for the player to land and stand before the first effect
SETTLE = 45


# --------------------------------------------------------------------------
# Samples
# --------------------------------------------------------------------------

def voice(library, number, language="english"):
    """(samples int16 [n, channels], rate) of a voice, or None if the disc has none by that number."""
    data = library.voice(library.voice_archive(language), number)
    return audio.decode(cpu.library(), data) if data else None


def music(library, name, seconds):
    """The same of a music, going around for so long."""
    data = library.play_file(library.music_file(sa1.MUSIC_IDS.index(name)))
    found = audio.decode(cpu.library(), data) if data else None
    if found is None:
        return None
    samples, rate = found
    want = max(1, int(seconds * rate))
    if len(samples) < want:
        samples = np.tile(samples, (want // len(samples) + 1, 1))
    return samples[:want], rate


def effects(library, bank, wanted):
    """What the game's sound effects sound like. wanted are (number, volume, pan, pitch, steps): with steps, over
    and over for so long. Returns {each: (samples, rate) or None}."""
    land = level.Level()
    big = 500.0
    land.add_land([[(-big, 0, -big), (-big, 0, big), (big, 0, big)], [(-big, 0, -big), (big, 0, big), (big, 0, -big)]],
                  sa1.WORLD_SOLID, True)
    s = event.EventSession(library, land, "SONIC")
    out, marks = {}, []
    try:
        s.start()
        s.prepare(0x0100, [], [])
        bank_at = s.add_text(bank.encode("ascii", "replace")) if bank else 0

        def waits(n):
            yield s["event_wait"], [max(1, n)], None

        def script():
            yield from waits(1)
            if bank_at:
                yield s["sound_load_file"], [bank_at], None
            yield s.address("event_sound_init"), [6], None
            yield from waits(SETTLE)
            for w in wanted:
                number, volume, pan, pitch, steps = w
                marks.append((w, s.steps_done))
                if steps:
                    yield s.address("event_sound_start"), [0, number, steps], None
                    yield from waits(steps)
                    yield s.address("event_sound_stop"), [0], None
                    yield from waits(int(REST / STEP) + 1)
                else:
                    yield s.address("event_sound_play"), [number, volume, pan, pitch], None
                    yield from waits(int(LONGEST_EFFECT / STEP))
            marks.append((None, s.steps_done))

        def idle():
            while True:
                yield from waits(1)

        s.begin(script(), idle(), iter(()))
        s.audio.volumes(1.0, 1.0)
        s.audio.keep(True)
        steps = {}
        while s.step():
            steps[s.steps_done - 1] = np.concatenate(s.audio.kept)
            s.audio.kept.clear()
        silence = np.zeros((0, 2), np.int16)
        for (w, first), (_next, last) in zip(marks, marks[1:]):
            samples = np.concatenate([steps.get(i, silence) for i in range(first, last)] or [silence])
            loud = np.nonzero(np.abs(samples).max(1) > QUIET)[0] if len(samples) else ()
            out[w] = (samples[:loud[-1] + 1], audio.RATE) if len(loud) else None
    finally:
        s.close()
    return out


# --------------------------------------------------------------------------
# As sounds of the .blend
# --------------------------------------------------------------------------

def _write(samples, rate):
    """A temporary file of samples: Ogg Vorbis, or WAV where Blender can't write that."""
    handle, path = tempfile.mkstemp(".ogg", "sas_sound_")
    os.close(handle)
    try:
        import aud
        aud.Sound.buffer(np.ascontiguousarray(samples, np.float32) / 32768.0, rate).write(
            path, rate, samples.shape[1], aud.FORMAT_S16, aud.CONTAINER_OGG, aud.CODEC_VORBIS, 192000)
        if os.path.getsize(path) > 0:
            return path
    except Exception:  # pylint: disable=broad-except
        pass  # built without the encoder
    os.remove(path)
    path = path[:-4] + ".wav"
    with wave.open(path, "wb") as out:
        out.setnchannels(samples.shape[1])
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(samples.astype("<i2").tobytes())
    return path


def keep(samples, rate, name, made):
    """A sound in the .blend, packed."""
    path = _write(samples, rate)
    try:
        sound = bpy.data.sounds.load(path)
        sound.pack()
    finally:
        os.remove(path)
    sound.name = name
    sound[MADE] = made
    return sound


def strip_of(strips, name, sound, channel, frame):
    """A strip that plays a sound. The sequencer only makes one of a file, so a packed sound is let out for it."""
    if sound.packed_file is None:
        return strips.new_sound(name, sound.filepath, channel, frame)
    handle, path = tempfile.mkstemp(os.path.splitext(sound.filepath)[1] or ".wav", "sas_sound_")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(sound.packed_file.data)
        strip = strips.new_sound(name, path, channel, frame)
        passing = strip.sound
        strip.sound = sound
        bpy.data.sounds.remove(passing)
    finally:
        os.remove(path)
    return strip


def command_key(cs, c):
    """What of the disc a command plays."""
    if c.type == 'VOICE':
        return "voice %d %s" % (c.ivalue, cs.voice_language)
    if c.type == 'MUSIC':
        return "music %s %d" % (c.music, max(30, cs.length - c.step))
    if c.type == 'SOUND':
        return "effect %s %d %d %d %d" % (cs.sound_bank, c.ivalue, c.ivalue2, c.ivalue3, c.ivalue4)
    return "loop %s %d %d" % (cs.sound_bank, c.ivalue, max(1, c.duration or 60))


def _effect_of(c):
    if c.type == 'SOUND':
        return c.ivalue, c.ivalue2, c.ivalue3, c.ivalue4, 0
    return c.ivalue, 0, 0, 0, max(1, min(c.duration or 60, 900))


def fetch(library, cs, commands):
    """Give commands the disc's sounds. One with a sound of the user's own keeps it. Returns what the disc doesn't have."""
    wanted, missing = {}, []
    held = {s.get(MADE): s for s in bpy.data.sounds if s.get(MADE)}
    for c in commands:
        if c.type not in KINDS or c.sound is not None and not c.sound.get(MADE):
            continue
        key = command_key(cs, c)
        if c.sound is not None and c.sound.get(MADE) == key:
            continue
        c.sound = held.get(key)
        if c.sound is None:
            wanted.setdefault(key, []).append(c)
    of_game = {key: _effect_of(cmds[0]) for key, cmds in wanted.items() if cmds[0].type in ('SOUND', 'SOUND_START')}
    played = effects(library, cs.sound_bank, list(dict.fromkeys(of_game.values()))) if of_game else {}
    for key, cmds in wanted.items():
        c = cmds[0]
        if c.type == 'VOICE':
            found, name = voice(library, c.ivalue, cs.voice_language), "Voice %d" % c.ivalue
        elif c.type == 'MUSIC':
            found = music(library, c.music, (cs.length - c.step) * STEP if cs.length > c.step + 30 else 1.0)
            name = c.music[6:].replace("_", " ").title()
        else:
            found, name = played.get(of_game[key]), "Effect %#x" % c.ivalue
        if found is None:
            missing.append(name)
            continue
        sound = keep(*found, name, key)
        for c in cmds:
            c.sound = sound
    return missing


def drop_unused():
    """Take out of the .blend the disc's sounds that nothing plays any more."""
    for s in list(bpy.data.sounds):
        if s.get(MADE) and not s.users:
            bpy.data.sounds.remove(s)


def lay(context, cs):
    """Strips of the commands' sounds in the sequencer. Returns how many."""
    scene = context.scene
    strips = compat.vse_strips(scene, create=True)
    if strips is None:
        return 0
    prefix = "SAS %s " % cs.event_name()
    for s in list(strips):
        if s.name.startswith(prefix):
            strips.remove(s)
    n = 0
    for c in cs.commands:
        if c.type in ('VOICE', 'SOUND') and c.sound is not None and c.sound.get(MADE, command_key(cs, c)) != command_key(cs, c):
            c.sound = None  # its number was changed since
    for c in sorted((c for c in cs.commands if c.enabled and c.sound is not None and c.type in CHANNELS), key=lambda c: c.step):
        frame = int(round(timeline_frame(scene, cs, c.step)))
        channel = CHANNELS[c.type]
        try:
            strip = strip_of(strips, prefix + str(c.step), c.sound, channel, frame)
        except (RuntimeError, AttributeError, OSError):
            continue
        ends = None
        if c.type == 'SOUND_START' and c.duration > 0:
            ends = frame + int(round(timeline_frame(scene, cs, c.duration) - cs.start_frame))
        elif c.type == 'MUSIC':
            ends = int(round(timeline_frame(scene, cs, cs.length)))
        if ends is not None and frame < ends < strip.frame_final_end:
            strip.frame_final_end = ends
        n += 1
    drop_unused()
    return n


def timeline_frame(scene, cs, step):
    from . import timeline
    return timeline.step_to_frame(scene, cs, step)


# --------------------------------------------------------------------------
# Listening
# --------------------------------------------------------------------------

_playing = {"device": None, "handle": None, "samples": None}


def listen(samples, rate):
    """Play samples on the computer's device, in place of what was playing."""
    import aud
    stop()
    if _playing["device"] is None:
        _playing["device"] = aud.Device()
    _playing["samples"] = np.ascontiguousarray(samples, np.float32) / 32768.0
    _playing["handle"] = _playing["device"].play(aud.Sound.buffer(_playing["samples"], rate))


def is_playing():
    handle = _playing["handle"]
    try:
        return handle is not None and bool(handle.status)
    except Exception:  # pylint: disable=broad-except
        return False


def stop():
    handle, _playing["handle"] = _playing["handle"], None
    if handle is not None:
        try:
            handle.stop()
        except Exception:  # pylint: disable=broad-except
            pass  # it had ended


# --------------------------------------------------------------------------
# Mouths
# --------------------------------------------------------------------------

def loudness(samples, rate):
    """How loud a voice is at each step of a cutscene, from 0 to 1."""
    mono = samples.astype(np.float64).mean(1)
    size = rate * STEP
    n = max(1, int(np.ceil(len(mono) / size)))
    rms = np.array([np.sqrt(np.mean(mono[int(i * size):max(int(i * size) + 1, int((i + 1) * size))] ** 2)) for i in range(n)])
    top = np.percentile(rms, 95)
    if top < 1.0:
        return np.zeros(n)
    # a mouth takes a few steps to open: what is over sooner it can only go along with
    near = np.exp(-0.5 * (np.arange(-4, 5) / 1.5) ** 2)
    smooth = np.convolve(np.pad(rms, 4, mode="edge"), near / near.sum(), "valid")
    return np.clip(smooth / top, 0.0, 1.0)


def letters(library, samples, rate, shapes=20):
    """The text of a talk command that moves a mouth as a voice does."""
    return mouth.fit(library.mouth_scripts(), loudness(samples, rate), shapes)
