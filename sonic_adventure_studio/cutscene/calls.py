# SPDX-License-Identifier: GPL-3.0-or-later
"""A compiled cutscene as the calls its event script makes.

The C exporter prints these calls and live.py has the game make them, so what
plays in Blender is what the exported script does.
"""

from ..core import sa1

FOLLOW = {
    'FOLLOW': "event_camera_follow",
    'HEADING': "event_camera_follow_heading",
    'LOCAL': "event_camera_follow_local",
}
#: the priority up to which an operation sets an actor up (compile.PRIO_SETUP)
SETUP = 1
EASES = {'LINEAR': 0, 'SMOOTH': 1}
GROUND = {'GROUND': 1, 'SLOPE': 3, 'IGNORE': 0}


class Arg:
    """An argument: its C text, and what the game gets.

    kind is 'int' or 'float' (value), 'player' (the task of player value), 'slot' (the task in the event's slot
    value), 'slot_at' (that slot's address), 'symbol' (the address of value), 'address' (value itself), 'text' (a
    string), 'message' (the event's message number value), or 'loop' and 'track' (for the messages' thread)."""

    __slots__ = ("kind", "value", "text")

    def __init__(self, kind, value, text):
        self.kind, self.value, self.text = kind, value, text


def integer(v, text=None):
    return Arg('int', int(v), text or "%d" % v)


def real(v, text=None):
    return Arg('float', float(v), text or sa1.c_float(v))


def angle(v):
    v = int(round(v)) & 0xFFFF
    return Arg('int', v, "0" if v == 0 else "0x%04x" % v)


def point(p):
    return [real(c) for c in p]


def angles(a):
    return [angle(c) for c in a]


def ease(e):
    return Arg('int', EASES.get(e, 0), sa1.EASE_C.get(e, "EVENT_EASE_LINEAR"))


def task(who):
    """who is a compile.TaskRef."""
    if who.player is not None:
        return Arg('player', who.player, "event_get_player(%d)" % who.player)
    return Arg('slot', who.slot, who.slot)


def slot_at(name):
    return Arg('slot_at', name, "&" + name)


def symbol(name, address=True):
    return Arg('symbol', name.lstrip("&"), ("&" + name.lstrip("&")) if address else name)


def model(m):
    """m is a symbol, or a compile.ModelRef."""
    return symbol(m) if isinstance(m, str) else Arg('address', m.address, m.text)


def text(s, c_name=None):
    return Arg('text', s, c_name or sa1.c_string(s))


def repeat(on):
    return Arg('int', 1 if on else 0, "EVENT_REPEAT" if on else "0")


class Call:
    __slots__ = ("name", "args", "out", "text")

    def __init__(self, name, *args, out=None, text=None):
        self.name = name
        self.args = args
        self.out = out  # the slot its result goes to
        self.text = text

    def c(self):
        if self.text:
            return self.text
        return "%s%s(%s);" % (self.out + " = " if self.out else "", self.name, ", ".join(a.text for a in self.args))


class Lines:
    """C that goes into the exported script as it is. The game's own run in Blender reads what it can (c_lines)."""

    __slots__ = ("lines", "comment", "command")

    def __init__(self, lines, comment=False, command=None):
        self.lines, self.comment = lines, comment
        self.command = command  # which of the cutscene's commands they are


class _TextThread:
    kind, args = "text_thread", {}


TEXT_THREAD = _TextThread()


#: player_set_mode's mode that turns Sonic super (src/player/player.h)
MODE_SUPER = 46
SUPER_TEXT = ("if (!(player_get(0)->upgrades & PLAYER_SONIC_SUPER)) {\n"
              "    player_set_mode(0, PLAYER_MODE_SUPER);\n}")
#: said of the wait before step 0, which the importer knows it by
LEAD_IN = "nothing shows for an event's first steps: the cutscene starts after them"
#: where the script's step 0 begins
START = Lines([])


def kill(slot):
    return Call("event_kill_task", slot_at(slot), text="EVENT_KILL(%s);" % slot)


def face_function(event):
    """The name of what the script has a face put on with. SAS writes it: the game has no function of its own for that."""
    return "%s_face" % event


def of(op, fade, text_macro):
    """The calls of one compiled operation. fade is the name of the fade's slot."""
    k, a = op.kind, op.args
    if k == "camera_pos":
        return [Call("event_camera_set_pos", ease(a["ease"]), integer(a["steps"]), *point(a["pos"]))]
    if k == "camera_ang":
        return [Call("event_camera_set_ang", ease(a["ease"]), integer(a["steps"]), *angles(a["ang"]))]
    if k == "camera_fov":
        return [Call("event_camera_set_fov", ease(a["ease"]), integer(a["steps"]), angle(a["fov"]))]
    if k == "camera_look_at":
        return [Call("event_camera_look_at", ease(a["ease"]), integer(a["steps"]), *point(a["pos"]), angle(a["roll"]))]
    if k == "camera_look_task":
        return [Call("event_camera_look_at_task", ease(a["ease"]), integer(a["steps"]), task(a["task"]),
                     *point(a["offset"]), angle(a["roll"]))]
    if k == "camera_look_clear":
        return [Call("event_camera_look_clear")]
    if k == "camera_follow":
        return [Call(FOLLOW.get(a["mode"], "event_camera_follow"), task(a["task"]))]
    if k == "camera_follow_clear":
        return [Call("event_camera_follow_clear")]
    if k == "place_actor":
        return [Call("event_place_actor", slot_at(a["slot"]), *point(a["pos"]), *angles(a["ang"]))]
    if k == "place_task":
        return [Call("event_place_task", slot_at(a["slot"]), symbol(a["create"], False), *point(a["pos"]), *angles(a["ang"]))]
    if k == "create_player":
        x, y, z = a["ang"]
        return [Call("event_create_player", integer(a["player"]), symbol(a["step_fn"], False), *point(a["pos"]),
                     angle(x), angle(sa1.set_ang_y(y)), angle(z))]
    if k == "go_super":
        n = a["player"]
        mode = Arg('int', MODE_SUPER, "PLAYER_MODE_SUPER")
        # the level's own player may be super as it is
        return [Call("player_set_mode", integer(n), mode, text=None if n else SUPER_TEXT)]
    if k == "kill_task":
        return [Call("event_kill_task", slot_at(a["slot"]))]
    if k == "kill_player":
        return [Call("event_kill_player", integer(a["player"]))]
    if k == "set_pos":
        return [Call("event_set_pos", task(a["task"]), *point(a["pos"]))]
    if k == "set_ang":
        x, y, z = a["ang"]
        return [Call("event_set_ang", task(a["task"]), angle(x), angle(sa1.set_ang_y(y)), angle(z))]
    if k == "set_flags":
        return [Call("event_set_flags", task(a["task"]),
                     Arg('int', GROUND.get(a["ground"], 0), sa1.GROUND_C.get(a["ground"], "EVENT_IGNORE_GROUND")))]
    if k == "set_offset":
        return [Call("event_set_offset", task(a["task"]), *point(a["offset"]))]
    if k == "set_shadow":
        return [Call("event_set_shadow", task(a["task"]), real(a["size"]))]
    if k == "move":
        return [Call("event_move", task(a["task"]), *point(a["pos"]), *point(a["to"]), integer(a["steps"]))]
    if k == "move_turn":
        return [Call("event_move_turn", task(a["task"]), *point(a["pos"]), *point(a["to"]), *angles(a["ang"]),
                     *angles(a["to_ang"]), integer(a["steps"]))]
    if k == "run_to":
        if a.get("speed", 0.0) > 0.0:
            return [Call("event_run_to_speed", task(a["task"]), *point(a["pos"]), real(a["speed"]), real(0.0))]
        return [Call("event_run_to", task(a["task"]), *point(a["pos"]))]
    if k == "turn_to":
        return [Call("event_turn_to", task(a["task"]), angle(a["ang"]))]
    if k == "play_action":
        return [Call("event_play_action", task(a["task"]), symbol(a["action"]), symbol(a["texlist"]), real(a["speed"]),
                     repeat(a["repeat"]), integer(a["blend"]))]
    if k == "play_motion":
        return [Call("event_play_motion", task(a["task"]), model(a["model"]), symbol(a["motion"]), symbol(a["texlist"]),
                     real(a["speed"]), repeat(a["repeat"]), integer(a["blend"]))]
    if k == "play_path":
        return [Call("event_play_path", task(a["task"]), symbol(a["path"]), real(a["speed"]), integer(0))]
    if k == "clear_motions":
        return [Call("event_clear_motions", task(a["task"]))]
    if k == "look_at":
        return [Call("event_look_at", task(a["task"]), *point(a["pos"]))]
    if k == "look_task":
        return [Call("event_look_at_task", task(a["task"]), task(a["target"]), *point(a["offset"]))]
    if k == "look_clear":
        return [Call("event_look_clear", task(a["task"]))]
    if k == "talk_start":
        said = symbol(a["symbol"], False) if "symbol" in a else text(a["text"])
        return [Call("event_talk_start", task(a["task"]), said)]
    if k == "face":
        keys = integer(0, "NULL") if a["keys"] is None else symbol(a["keys"], False)
        return [Call(face_function(fade[:-len("_fade")]), task(a["task"]), keys, integer(1 if a["once"] else 0))]
    if k == "talk_stop":
        return [Call("event_talk_stop", task(a["task"]))]
    if k == "message":
        if "symbol" in a:
            return [Call("event_message_show", symbol(a["symbol"], False))]
        return [Call("event_message_show", Arg('message', a["index"], "%s(%d)" % (text_macro, a["index"])))]
    if k == "message_close":
        return [Call("event_message_close")]
    if k == "voice":
        return [Call("event_voice_play", integer(a["voice"]))]
    if k == "sound":
        return [Call("event_sound_play", integer(a["se"], "0x%x" % a["se"]), integer(a["volume"]), integer(a["pan"]),
                     integer(a["pitch"]))]
    if k == "sound_start":
        return [Call("event_sound_start", integer(a["slot"]), integer(a["se"], "0x%x" % a["se"]), integer(a["steps"]))]
    if k == "sound_volume":
        return [Call("event_sound_fade_volume", integer(a["slot"]), integer(a["volume"]), integer(a["steps"]))]
    if k == "sound_stop":
        return [Call("event_sound_stop", integer(a["slot"]))]
    if k == "music":
        return [Call("stream_request_music", Arg('int', sa1.MUSIC_IDS.index(a["music"]), a["music"]))]
    if k == "music_stop":
        return [Call("stream_stop_music")]
    if k == "fade":
        d, way = a["steps"], a["direction"]
        speed = real(way / d, "%s1.0F / %d.0F" % ("-" if way < 0 else "", d)) if way else real(0.0)
        return [kill(fade), Call("event_fade_create", speed, real(a["alpha"]), *point(a["color"]), out=fade)]
    if k == "fade_kill":
        return [kill(fade)]
    if k == "wait":
        return [Call("event_wait", integer(a["steps"]))] if a["steps"] > 0 else []
    if k == "comment":
        return [Lines([a["text"]], True)]
    if k == "custom":
        return [Lines(a["lines"], command=a["command"])]
    if k == "text_thread":
        name = fade[:-len("_fade")] + "_text"
        return [Call("thread_create_child", integer(0, "NULL"), Arg('loop', 0, "(void *)%s_run" % name), Arg('track', 0, "NULL"),
                     integer(0), out=name)]
    return [Lines(["/* SAS: unknown op %s */" % k])]


# --------------------------------------------------------------------------
# The script's own time
# --------------------------------------------------------------------------

#: steps event_message_show takes to fade the window in with its text, and to go from one text to the next,
#: and event_message_close to fade both out (bitmap_fade_in, _out_text, _in_text and _out in src/system/util.c)
MESSAGE_IN, MESSAGE_CHANGE, MESSAGE_OUT = 20, 18, 22
MESSAGES = ("message", "message_close")


def closes_at(cs, message):
    """The step at which the window of a Message command closes, or None. When another text comes before the
    window could fade out it stays, and the game goes from the one text to the other as its own events do."""
    if message.duration <= 0:
        return None
    end = message.step + message.duration
    if any(c.type == 'MESSAGE' and c.enabled and message.step < c.step < end + MESSAGE_OUT and
           (c.text_symbol or any(c.text_for(l) for l in sa1.TEXT_LANGUAGES)) for c in cs.commands):
        return None
    return end


class Timing:
    """When a script gets to each of its operations. Its waits are not all that takes time: a message holds it while
    it fades, and a voice may wait for the one before."""

    def __init__(self, ops, lengths, apart=False):
        """apart leaves the messages to a thread of their own."""
        self.steps = []  # (steps to wait first, operation, the step it runs at)
        self.late = []   # those that can't be on time, and when they run
        self.now = self.voice_end = 0
        self.shown = False
        for op in ops:
            self._add(op, lengths, apart)

    def _add(self, op, lengths, apart):
        gap = max(0, op.step - self.now)
        at = self.now + gap
        if op.kind == "voice" and op.args["after"]:
            if self.now < op.step <= self.voice_end:
                gap = 0  # the voice before holds it until then
            at = max(at, self.voice_end)
        if at > op.step:
            self.late.append((op, at))
        self.steps.append((gap, op, at))
        self.now = at
        if op.kind == "wait":
            self.now += op.args["steps"]
        elif op.kind == "custom":
            self.now += op.args["holds"]
        elif op.kind == "voice":
            self.voice_end = at + lengths.get(op.args["voice"], 0)
        elif op.kind == "message" and not apart:
            self.now += MESSAGE_CHANGE if self.shown else MESSAGE_IN
            self.shown = True
        elif op.kind == "message_close" and not apart:
            self.now += MESSAGE_OUT if self.shown else 0
            self.shown = False


def texts_apart(compiled):
    """Whether the messages need a thread of their own for everything to be on time."""
    ops = compiled.sorted_ops()
    if not any(o.kind in MESSAGES for o in ops):
        return False
    inline = Timing(ops, compiled.lengths)
    # past the end, a fade takes the script longer than its length
    return len(inline.late) > len(Timing(ops, compiled.lengths, True).late) or inline.now > compiled.length


def texts(compiled, fade, text_macro):
    """The calls of the messages' thread, when they have one."""
    timing = Timing([o for o in compiled.sorted_ops() if o.kind in MESSAGES], compiled.lengths)
    for op, at in timing.late:
        if at - op.step > 2:
            compiled.warn("Step %d: the message before is still fading, so this one is %d steps late" % (op.step, at - op.step))
    out = []
    for gap, op, _at in timing.steps:
        if gap:
            out.append(Call("event_wait", integer(gap)))
        out += of(op, fade, text_macro)
    return out


def _voice(compiled, op, at, playing):
    """A voice's call. playing is (the voice before, the step it ends at)."""
    number = op.args["voice"]
    if op.args["after"] or playing is None:
        return [Call("event_voice_play", integer(number))]
    before, end = playing
    if before in compiled.lengths and end <= at:
        return [Call("event_voice_play", integer(number))]
    if before in compiled.lengths:
        compiled.warn("Step %d: voice %d cuts voice %d short by %.1f s" % (
            op.step, number, before, (end - at) / sa1.EVENT_STEPS_PER_SECOND))
    # event_voice_play would wait for the one before
    return [Call("stream_request_voice", integer(number))]


def _places_player(op):
    """Whether it is where a player starts out, not a command given one."""
    return op.prio <= SETUP and (op.kind == "create_player" or getattr(op.args.get("task"), "player", None) is not None)


def play(compiled, fade, text_macro):
    """The calls of the script's EVENT_PLAY, waits and all."""
    st = compiled.settings
    out = []
    if st["take_control"]:
        out += [Call("event_camera_take"), Call("event_pads_off"), Call("event_take_control")]
    out.append(Call("event_wait", integer(1)))
    if st["sound_bank"]:
        out.append(Call("sound_load_file", text(st["sound_bank"])))
    if st["reset_player"]:
        out.append(Call("event_reset_player", integer(0)))
    if st["sound_slots"] > 0:
        out.append(Call("event_sound_init", integer(st["sound_slots"])))
    ops = compiled.sorted_ops()
    if compiled.lead_in > 1:
        # players come in falling, and take some steps to land and stand: have them do it in the dark
        early = [o for o in ops if o.step == 0 and _places_player(o)]
        ops = [o for o in ops if o not in early]
        for o in early:
            out += of(o, fade, text_macro)
        out.append(Lines([LEAD_IN], True))
        dark = compiled.lead_in - 1
        supers = [o for o in ops if o.kind == "go_super" and o.step == 1]
        if supers and dark > 1:
            ops = [o for o in ops if o not in supers]
            out.append(Call("event_wait", integer(1)))
            for o in supers:
                out += of(o, fade, text_macro)
            dark -= 1
        out.append(Call("event_wait", integer(dark)))
    out.append(START)
    apart = texts_apart(compiled)
    if apart:
        compiled.uses.add("text_thread")
        out += of(TEXT_THREAD, fade, text_macro)
        ops = [o for o in ops if o.kind not in MESSAGES]
    timing = Timing(ops, compiled.lengths)
    for op, at in timing.late:
        compiled.warn("Step %d runs late, at %d, after an earlier hold" % (op.step, at))
    playing = None
    for gap, op, at in timing.steps:
        if gap:
            out.append(Call("event_wait", integer(gap)))
        if op.kind == "voice":
            out += _voice(compiled, op, at, playing)
            playing = op.args["voice"], at + compiled.lengths.get(op.args["voice"], 0)
        else:
            out += of(op, fade, text_macro)
    if compiled.length > timing.now:
        out.append(Call("event_wait", integer(compiled.length - timing.now)))
    return out


def end(compiled, fade):
    """The calls of its EVENT_END."""
    st = compiled.settings
    out = []
    if "text_thread" in compiled.uses:
        name = fade[:-len("_fade")] + "_text"
        out.append(Call("thread_destroy", Arg('slot', name, name),
                        text="if (%s != NULL) {\n    thread_destroy(%s);\n    %s = NULL;\n}" % (name, name, name)))
    if st["take_control"]:
        out += [Call("event_camera_release"), Call("event_pads_on")]
    if st["reset_player"]:
        out.append(Call("event_reset_player", integer(0)))
    if st["sound_slots"] > 0:
        out.append(Call("event_sound_stop_all"))
    out.append(Call("event_move_stop_all"))
    if "fade" in compiled.uses:
        out.append(kill(fade))
    out += [Call("event_kill_task", slot_at(s)) for s in dict.fromkeys(compiled.slots) if s != fade]
    out += [Call("event_kill_player", integer(p)) for p in sorted(set(compiled.new_players))]
    return out
