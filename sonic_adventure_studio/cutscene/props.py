# SPDX-License-Identifier: GPL-3.0-or-later
"""Cutscenes: SA1 events made of actors and timed commands.

An SA1 event script is a list of calls separated by event_wait(steps). SAS
keeps the same model: every command has the absolute step it runs at, and
export puts the waits back in between. A step is 1/30 s: the game takes one a
frame while an event plays, not the two of normal play.
"""

import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    FloatVectorProperty,
    IntProperty,
    PointerProperty,
    StringProperty,
)

from ..core import sa1
from ..disc.library import tables

#: marks the cutscenes whose steps are 1/30 s
STEPS_VERSION = 4

# type, label, description, icon, category
COMMANDS = (
    # camera
    ('CAMERA_POS', "Camera Position", "event_camera_set_pos: move the camera to a point", 'CAMERA_DATA', "Camera"),
    ('CAMERA_ANG', "Camera Angles", "event_camera_set_ang: turn the camera", 'ORIENTATION_GIMBAL', "Camera"),
    ('CAMERA_FOV', "Camera Angle of View", "event_camera_set_fov", 'VIEW_PERSPECTIVE', "Camera"),
    ('CAMERA_LOOK_AT', "Camera Look At Point", "event_camera_look_at: keep aiming at a point", 'PIVOT_CURSOR', "Camera"),
    ('CAMERA_LOOK_ACTOR', "Camera Look At Actor", "event_camera_look_at_task: keep aiming at an actor", 'HIDE_OFF', "Camera"),
    ('CAMERA_LOOK_CLEAR', "Camera Stop Looking", "event_camera_look_clear", 'HIDE_ON', "Camera"),
    ('CAMERA_FOLLOW', "Camera Follow Actor", "event_camera_follow / _heading / _local", 'CON_CHILDOF', "Camera"),
    ('CAMERA_FOLLOW_CLEAR', "Camera Stop Following", "event_camera_follow_clear", 'UNLINKED', "Camera"),
    # actors
    ('SET_POS', "Set Position", "event_set_pos: place an actor", 'OBJECT_ORIGIN', "Actor"),
    ('SET_ANG', "Set Angles", "event_set_ang: turn an actor", 'DRIVER_ROTATIONAL_DIFFERENCE', "Actor"),
    ('MOVE', "Move", "event_move: slide an actor from one point to another", 'TRACKING_FORWARDS', "Actor"),
    ('RUN_TO', "Run To", "event_run_to: a player runs to a point by itself", 'FORWARD', "Actor"),
    ('TURN_TO', "Turn To", "event_turn_to: a player turns to a heading", 'LOOP_FORWARDS', "Actor"),
    ('PLAY_ACTION', "Play Action", "event_play_action: queue an NJS_ACTION (model + motion)", 'ARMATURE_DATA', "Actor"),
    ('PLAY_MOTION', "Play Motion", "event_play_motion: queue a motion on a model", 'ACTION', "Actor"),
    ('CLEAR_MOTIONS', "Clear Motions", "event_clear_motions: drop the queued motions", 'X', "Actor"),
    ('LOOK_AT', "Look At Point", "event_look_at: turn the head to a point", 'VIS_SEL_11', "Actor"),
    ('LOOK_ACTOR', "Look At Actor", "event_look_at_task: turn the head to another actor", 'USER', "Actor"),
    ('LOOK_CLEAR', "Stop Looking", "event_look_clear", 'VIS_SEL_00', "Actor"),
    ('TALK_START', "Talk", "event_talk_start: move the mouth to a text", 'OUTLINER_DATA_SPEAKER', "Actor"),
    ('TALK_STOP', "Stop Talking", "event_talk_stop: the still head again, after a face too", 'MUTE_IPO_ON', "Actor"),
    ('FACE', "Face", "Hold a face until it talks or stops", 'MONKEY', "Actor"),
    ('SET_GROUND', "Ground Mode", "event_set_flags: stand on the ground, lean with it, or ignore it", 'SNAP_FACE', "Actor"),
    ('SET_SHADOW', "Shadow", "event_set_shadow: shadow size, 0 for none", 'LIGHT_SUN', "Actor"),
    # text and sound
    ('MESSAGE', "Message", "event_message_show: a line of text, in every language", 'SYNTAX_OFF', "Text & Sound"),
    ('MESSAGE_CLOSE', "Close Message", "event_message_close", 'PANEL_CLOSE', "Text & Sound"),
    ('VOICE', "Voice", "event_voice_play: a voice line by number", 'REC', "Text & Sound"),
    ('SOUND', "Sound Effect", "event_sound_play: a sound effect by number", 'SPEAKER', "Text & Sound"),
    ('SOUND_START', "Start Sound Loop", "event_sound_start: a looping sound in a slot", 'PLAY_SOUND', "Text & Sound"),
    ('SOUND_VOLUME', "Fade Sound Loop", "event_sound_fade_volume", 'IPO_EASE_IN_OUT', "Text & Sound"),
    ('SOUND_STOP', "Stop Sound Loop", "event_sound_stop", 'SNAP_FACE', "Text & Sound"),
    ('MUSIC', "Music", "stream_request_music", 'FILE_SOUND', "Text & Sound"),
    # screen and script
    ('FADE', "Fade", "event_fade_create: fade the screen to or from a color", 'IMAGE_ALPHA', "Script"),
    ('WAIT', "Hold", "event_wait: an extra wait (the timeline adds waits by itself)", 'TIME', "Script"),
    ('COMMENT', "Comment", "A C comment in the script", 'TEXT', "Script"),
    ('CUSTOM', "Custom C", "Lines of C, written as they are", 'SCRIPT', "Script"),
)

#: the numbers files know commands by: one that is new in the middle of the list gets one of its own
_LATER = {'FACE': 64}
COMMAND_ITEMS = [(c[0], c[1], c[2], c[3], _LATER.get(c[0], i))
                 for i, c in [(sum(b[0] not in _LATER for b in COMMANDS[:n]), c) for n, c in enumerate(COMMANDS)]]
COMMAND_BY_KEY = {c[0]: c for c in COMMANDS}
CAMERA_TYPES = {c[0] for c in COMMANDS if c[4] == "Camera"}
ACTOR_TYPES = {c[0] for c in COMMANDS if c[4] == "Actor"}
MOUTH_TYPES = ('TALK_START', 'TALK_STOP', 'FACE')

ACTOR_KINDS = (
    ('PLAYER', "Player", "A player already in the game: event_get_player(n)"),
    ('NEW_PLAYER', "New Player", "A character the event creates as player n: event_create_player"),
    ('SUPER', "Super Form", "What player n is from the step it appears at, when the game turns that Sonic super: player_set_mode"),
    ('ACTOR', "Actor", "A model the event places: event_place_actor, then motions"),
    ('TASK', "Task", "Any object made by a create function: event_place_task"),
)

TRANSFORM_EXPORTS = (
    ('NONE', "None", "The script never places it after it appears"),
    ('START', "Start Only", "Place it where the object is when it appears"),
    ('KEYS', "Jump To Keys", "event_set_pos / event_set_ang at each keyframe"),
    ('MOVE', "Move Between Keys", "event_move between keyframes: straight lines at even speed"),
    ('RUN', "Run Between Keys", "event_run_to each keyframe: the player runs there with its own physics"),
    ('PATH', "Follow Path", "Bake the animation into an event path: one point a step, exact"),
)

CAMERA_SOURCES = (
    ('MARKERS', "Scene Camera + Markers", "The scene camera, switched by timeline markers bound to cameras"),
    ('OBJECT', "One Camera", "Always the chosen camera object"),
    ('NONE', "Commands Only", "Only the camera commands of the timeline"),
)

FOLLOW_MODES = (
    ('FOLLOW', "Follow", "event_camera_follow: move by as much as the actor moves"),
    ('HEADING', "Heading", "event_camera_follow_heading: also turn with it about y"),
    ('LOCAL', "Local", "event_camera_follow_local: turn with it every way"),
)

FADE_MODES = (
    ('IN', "To Color", "Fade the screen into the color"),
    ('OUT', "From Color", "Fade the color away"),
    ('HOLD', "Hold Color", "Cover the screen with the color"),
    ('CLEAR', "Clear", "Remove the fade"),
)


ACTOR_GROUND_ITEMS = (
    ('DEFAULT', "As Created", "Leave it: a new actor stands on the ground and leans with it"),
) + tuple(sa1.GROUND_ITEMS)


def _redraw(_self, _context):
    from . import preview
    preview.tag_dirty()


_filling = False  # the texts of a disc's event are being put in, not edited


def _text_edited(self, context):
    """Words of one's own take the place of the disc's text."""
    if not _filling and self.text_symbol:
        self.text_symbol = ""
    _redraw(self, context)


def _presence_changed(self, context):
    from . import presence
    cs = next((c for c in context.scene.sas.cutscenes if any(a == self for a in c.actors)), None)
    if cs is not None:
        presence.lay(context.scene, cs)
    _redraw(self, context)


def _take_shown(self, context):
    from . import take
    take.show(self.id_data, self, self.show_take)
    _redraw(self, context)


class SAS_CutsceneActor(bpy.types.PropertyGroup):
    name: StringProperty(
        name="Name",
        description="Name of the actor; its task variable in the script is evXXXX_<name>",
        default="actor",
    )
    kind: EnumProperty(name="Kind", items=ACTOR_KINDS, default='ACTOR', update=_presence_changed)
    object: PointerProperty(
        name="Object",
        description="The Blender object standing in for this actor",
        type=bpy.types.Object,
    )
    player_index: IntProperty(name="Player", description="Player number (0 is the one you play)", default=0, min=0, max=7)
    character: EnumProperty(name="Character", items=sa1.CHARACTER_ENUM_ITEMS, default='SONIC')
    forward_axis: EnumProperty(
        name="Faces",
        description="Which local axis the object faces (players). SA1 player models, as SAIO imports them, face -X",
        items=[(k, k, "") for k in ('-X', '+X', '-Y', '+Y')],
        default='-X',
    )
    create_symbol: StringProperty(
        name="Create Function",
        description="For a Task: the C function that creates it, e.g. tikal_create",
        default="",
    )
    create_address: IntProperty(default=0, options={'HIDDEN'})  # of that function, in the event's file on the disc
    texlist: StringProperty(
        name="Texlist",
        description="NJS_TEXLIST its motions use, e.g. sonic_texlist. Empty: the character's",
        default="",
    )
    transform_export: EnumProperty(
        name="Movement",
        description="How the object's animation becomes script",
        items=TRANSFORM_EXPORTS,
        default='START',
    )
    pose_export: EnumProperty(
        name="Poses",
        description="How what it plays becomes script",
        items=(
            ('AUTO', "Automatic", "By its motions, or baked when its own action keys bones"),
            ('MOTIONS', "Motions", "Each motion key plays that motion. Small, and as the game's own events do it"),
            ('BAKE', "Bake", "Its pose at every step, whatever makes it: bone keys, constraints, layers. Exact, but large"),
        ),
        default='AUTO',
    )
    path_speed: FloatProperty(name="Path Speed", description="Points a step", default=1.0, min=0.01, soft_max=4.0)
    ground: EnumProperty(name="Ground", items=ACTOR_GROUND_ITEMS, default='DEFAULT')
    shadow: FloatProperty(name="Shadow", description="Shadow size, 0 for none", default=1.0, min=0.0, soft_max=4.0)
    custom_spawn: BoolProperty(
        name="Made by Custom C",
        description="Custom C commands create this task: the script only declares its slot and kills it at the end",
        default=False)
    spawn_step: IntProperty(name="Appears", description="Step it appears at", default=0, min=0, update=_presence_changed)
    despawn_step: IntProperty(name="Leaves", description="Step it is removed at, -1 for the end", default=-1, min=-1,
                              update=_presence_changed)
    note: StringProperty(name="Note", default="")

    def symbol(self, event_name):
        return "%s_%s" % (event_name, sa1.c_identifier(self.name, "actor"))

    def character_key(self):
        """Whose model it has: that of its object, when the disc's."""
        own = self.object.get("sas_character") if self.object is not None else None
        return own or self.character

    def default_texlist(self):
        if self.texlist:
            return self.texlist
        spec = tables()["characters"].get(self.character_key())
        if spec is not None:
            return spec["prefix"] + "_texlist"
        return sa1.CHARACTER_BY_KEY.get(self.character, sa1.CHARACTERS[0])[3]


def _own_cutscene(command):
    """The cutscene a command is of."""
    return command.id_data.path_resolve(command.path_from_id().rsplit(".commands[", 1)[0])


def _faces(self, _context):
    from . import faces
    actor = _own_cutscene(self).actor(self.actor)
    return faces.items(actor.object if actor is not None else None)


def _set_face(self, value):
    from . import preview
    self.ivalue = value
    preview.bake_mouths(bpy.context, _own_cutscene(self))
    preview.tag_dirty()


class SAS_CutsceneCommand(bpy.types.PropertyGroup):
    step: IntProperty(name="Step", description="When it runs, in steps (1/30 s) from the start", default=0, min=0, update=_redraw)
    type: EnumProperty(name="Command", items=COMMAND_ITEMS, default='CAMERA_POS', update=_redraw)
    enabled: BoolProperty(name="Enabled", default=True, update=_redraw)
    actor: StringProperty(name="Actor", description="The actor it acts on", default="")
    target_actor: StringProperty(name="Target", description="The other actor", default="")
    note: StringProperty(name="Note", default="")

    # timing / easing
    ease: EnumProperty(name="Ease", items=sa1.EVENT_EASE_ITEMS, default='LINEAR', update=_redraw)
    duration: IntProperty(name="Steps", description="How many steps it takes", default=0, min=0, update=_redraw)

    # positions are Blender coordinates; export converts them
    use_object: BoolProperty(name="From Object", description="Take the point from an object at this step", default=False, update=_redraw)
    target_object: PointerProperty(name="Object", type=bpy.types.Object, update=_redraw)
    vec: FloatVectorProperty(name="Point", subtype='TRANSLATION', size=3, default=(0.0, 0.0, 0.0), update=_redraw)
    vec2: FloatVectorProperty(name="To", subtype='TRANSLATION', size=3, default=(0.0, 0.0, 0.0), update=_redraw)
    offset: FloatVectorProperty(name="Offset", description="SA units, SA axes (y up)", size=3, default=(0.0, 6.0, 0.0), update=_redraw)
    sa_angles: FloatVectorProperty(
        name="SA Angles",
        description="Ninja angles x, y, z as the script writes them",
        subtype='EULER', size=3, default=(0.0, 0.0, 0.0), update=_redraw)
    roll: FloatProperty(name="Roll", subtype='ANGLE', default=0.0, update=_redraw)
    fov: FloatProperty(name="Angle of View", description="Horizontal", subtype='ANGLE', default=1.2217, min=0.05, max=3.0, update=_redraw)
    follow_mode: EnumProperty(name="Follow", items=FOLLOW_MODES, default='FOLLOW')
    ground: EnumProperty(name="Ground", items=sa1.GROUND_ITEMS, default='GROUND')

    # motions
    symbol: StringProperty(name="Action / Motion", description="C symbol of the NJS_ACTION or NJS_MOTION", default="")
    symbol2: StringProperty(name="Model", description="C symbol of the NJS_OBJECT (Play Motion)", default="")
    texlist: StringProperty(name="Texlist", description="C symbol of the NJS_TEXLIST. Empty: the actor's", default="")
    action: PointerProperty(name="Preview Action", description="Blender action to show for it", type=bpy.types.Action, update=_redraw)
    speed: FloatProperty(name="Speed", description="Motion frames a step (30 steps a second)", default=1.0, min=0.0, soft_max=4.0, update=_redraw)
    flags_repeat: BoolProperty(name="Repeat", description="EVENT_REPEAT: start over at the end unless another is queued", default=False, update=_redraw)
    blend: IntProperty(name="Blend", description="Draws spent blending in from the last motion", default=0, min=0, max=255)

    # voices
    after_voice: BoolProperty(
        name="After The Last",
        description="Wait for the voice before to end, as event_voice_play does. Off: start on this step whatever plays",
        default=False)

    # numbers
    ivalue: IntProperty(name="Number", default=0)
    ivalue2: IntProperty(name="Value 2", default=0)
    ivalue3: IntProperty(name="Value 3", default=0)
    ivalue4: IntProperty(name="Value 4", default=0)
    fvalue: FloatProperty(name="Size", default=1.0)
    music: EnumProperty(name="Music", items=sa1.MUSIC_ENUM_ITEMS, default='MUSIC_THESONIC')
    sound: PointerProperty(name="Preview Sound", description="Sound to hear in Blender for it", type=bpy.types.Sound, update=_redraw)

    # text
    text_japanese: StringProperty(name="Japanese", default="", update=_text_edited)
    text_english: StringProperty(name="English", default="", update=_text_edited)
    text_french: StringProperty(name="French", default="", update=_text_edited)
    text_spanish: StringProperty(name="Spanish", default="", update=_text_edited)
    text_german: StringProperty(name="German", default="", update=_text_edited)
    align: EnumProperty(name="Align", items=sa1.MESSAGE_ALIGN_ITEMS, default='LEFT', update=_text_edited)
    text_symbol: StringProperty(
        name="Text Symbol",
        description="A text the game already has (e.g. TEXT_1). Writing another text clears it",
        default="")
    face: EnumProperty(name="Face", description="Which of its talking head's faces", items=_faces, options={'SKIP_SAVE'},
                       get=lambda self: self.ivalue, set=_set_face)
    mouth: StringProperty(name="Mouth", description="Each letter A-Z picks one of SA1's mouth scripts", default="AIUEO", update=_text_edited)

    # screen
    fade_mode: EnumProperty(name="Fade", items=FADE_MODES, default='IN', update=_redraw)
    color: FloatVectorProperty(name="Color", subtype='COLOR', size=3, min=0.0, max=1.0, default=(0.0, 0.0, 0.0), update=_redraw)

    # script
    code: StringProperty(name="C", description="One line of C (use the text block for more)", default="")
    text_block: PointerProperty(name="Text", description="A text block of C lines", type=bpy.types.Text)

    def fill_texts(self, texts):
        """Show what the text its symbol names says in each language. texts are bytes, or None where unknown."""
        global _filling
        _filling = True
        try:
            for language, encoding, data in zip(sa1.TEXT_LANGUAGES, sa1.TEXT_ENCODINGS, texts):
                if data is not None:
                    self.align, text = sa1.read_message(data.decode(encoding, "replace"))
                    setattr(self, "text_" + language, text)
        finally:
            _filling = False

    def fill_mouth(self, mouth):
        global _filling
        _filling = True
        try:
            self.mouth = mouth
        finally:
            _filling = False

    def text_for(self, language):
        return getattr(self, "text_" + language, "")

    def display_text(self):
        for lang in ("english", "japanese", "french", "spanish", "german"):
            t = self.text_for(lang)
            if t:
                return t
        return self.text_symbol


class SAS_TexturePVM(bpy.types.PropertyGroup):
    """One entry of the event's texture list (struct texture_pvm)."""

    name: StringProperty(name="PVM", description="Name of the PVM file without extension, e.g. EV_HELI", default="")
    texlist: StringProperty(name="Texlist", description="C symbol of the NJS_TEXLIST it fills", default="")
    address: IntProperty(default=0, options={'HIDDEN'})  # of the texlist, in the event's file on the disc


class SAS_Cutscene(bpy.types.PropertyGroup):
    name: StringProperty(name="Name", default="Cutscene")
    textures: CollectionProperty(type=SAS_TexturePVM)
    active_texture: IntProperty(default=0)
    made_with: IntProperty(default=0, options={'HIDDEN'})  # 0: by SAS 0.3 or before, whose steps were 1/60 s
    event_id: IntProperty(
        name="Event",
        description="SA1 event number: the script exports as evXXXX (hex)",
        default=0x0100, min=0, max=0xFFFF)
    description: StringProperty(name="Description", default="")
    source_path: StringProperty(name="Imported From", default="", options={'HIDDEN'})
    start_frame: IntProperty(name="Start Frame", description="Blender frame of step 0", default=1, update=_redraw)
    length: IntProperty(name="Length", description="Steps (1/30 s)", default=300, min=1, update=_redraw)

    actors: CollectionProperty(type=SAS_CutsceneActor)
    active_actor: IntProperty(default=0)
    commands: CollectionProperty(type=SAS_CutsceneCommand)
    active_command: IntProperty(default=0)

    camera_source: EnumProperty(name="Camera", items=CAMERA_SOURCES, default='MARKERS', update=_redraw)
    camera_object: PointerProperty(name="Camera Object", type=bpy.types.Object, update=_redraw)
    camera_sample: EnumProperty(
        name="Sampling",
        items=(
            ('KEYS', "Keyframes", "One camera move per keyframe pair, eased like the keys (Linear, Sine In-Out)"),
            ('EVERY', "Every N Steps", "Sample the camera every N steps: follows any rig, constraint or curve"),
        ),
        default='KEYS',
    )
    camera_every: IntProperty(name="Every", description="Steps between camera samples", default=6, min=1, max=120)
    camera_tolerance: FloatProperty(
        name="Tolerance",
        description="How far (SA units) the exported camera may stray from Blender's; smaller gives more moves",
        default=0.25, min=0.001, soft_max=5.0)
    camera_fov: BoolProperty(name="Angle of View", description="Export the camera's angle of view", default=True)

    disc_names: StringProperty(default="", options={'HIDDEN'})  # JSON of disc.c_names.look_up

    lead_in: IntProperty(
        name="Lead-In",
        description="Steps the script waits before step 0. The game keeps the screen black for an event's first 16",
        default=16, min=0, max=600)
    take_control: BoolProperty(
        name="Take Control",
        description="Take the camera, turn the pads off and take control of the players while it plays",
        default=True)
    reset_player: BoolProperty(name="Reset Player", description="event_reset_player(0) at the start and end", default=True)
    sound_bank: StringProperty(name="Sound Bank", description="sound_load_file at the start, e.g. e_0001.mlt", default="")
    sound_slots: IntProperty(name="Sound Slots", description="event_sound_init count; 0 for none", default=6, min=0, max=32)
    declarations: PointerProperty(
        name="Declarations",
        description="A text block of C written at file scope after the includes: includes, externs, data",
        type=bpy.types.Text)
    local_declarations: StringProperty(
        name="Locals",
        description="Local variables of the script function, e.g. NJS_ACTION *action;",
        default="")
    show_subtitles: BoolProperty(name="Preview Subtitles", default=True, update=_redraw)
    preview_language: EnumProperty(
        name="Language",
        items=[(l, lab, "") for l, lab in zip(sa1.TEXT_LANGUAGES, sa1.TEXT_LANGUAGE_LABELS)],
        default='english', update=_redraw)

    voice_language: EnumProperty(
        name="Voices",
        description="The voices to hear in Blender",
        items=(('english', "English", ""), ('japanese', "Japanese", "")),
        default='english')

    take: PointerProperty(type=bpy.types.Collection)
    show_take: BoolProperty(
        name="Show Take",
        description="Show and render what the game made of the cutscene. Off: what you made, to edit it",
        default=False, update=_take_shown)

    def event_name(self):
        return "ev%04x" % self.event_id

    def actor(self, name):
        for a in self.actors:
            if a.name == name:
                return a
        return None


def update_old(scenes):
    """SAS 0.3 took a step for 1/60 s, and the game takes 1/30 s: keep the timing of cutscenes made with it.

    Those read from an event script have the script's own steps, which were right."""
    changed = []
    for scene in scenes:
        for cs in scene.sas.cutscenes:
            if cs.made_with:
                continue
            cs.made_with = STEPS_VERSION
            if cs.source_path.lower().endswith(".c"):
                continue
            cs.length = max(1, round(cs.length / 2))
            for a in cs.actors:
                a.spawn_step = round(a.spawn_step / 2)
                if a.despawn_step > 0:
                    a.despawn_step = round(a.despawn_step / 2)
            for c in cs.commands:
                c.step = round(c.step / 2)
                if c.duration:
                    c.duration = max(1, round(c.duration / 2))
            changed.append(cs.name)
    if changed:
        print("SAS: cutscene steps are 1/30 s now, as in the game. Kept the timing of: %s" % ", ".join(changed))
    return changed


@bpy.app.handlers.persistent
def _loaded(_path):
    update_old(bpy.data.scenes)


classes = (
    SAS_CutsceneActor,
    SAS_CutsceneCommand,
    SAS_TexturePVM,
    SAS_Cutscene,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.app.handlers.load_post.append(_loaded)


def unregister():
    bpy.app.handlers.load_post.remove(_loaded)
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
