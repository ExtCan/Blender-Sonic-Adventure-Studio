# Sonic Adventure Studio (SAS)

![Sonic charging a light speed dash on a level made in Blender](sonic_adventure_studio/manual/img/hero.jpg)

A Blender add-on for making **Sonic Adventure (SA1)** cutscenes, and for playing
Sonic Adventure on your own level geometry: the game itself, run from your disc.

* **Cutscenes**: cast the game's characters, frame shots, key their motions and
  have them speak with the game's own voices, all on Blender's timeline. Then
  have the game itself play it in the viewport, bake what it shows into a take
  to render, or export a decomp event script (`evXXXX/script.c`, `script.h`,
  `head.c`) for the SA1 decompilation. The game's own events can be brought in
  and changed.
* **Play mode**: mark objects collidable, tag materials with a surface type
  (grass, sand, ice, water, hurt, cling…), drop in springs, dash panels, rings
  and a player start, and press Play. SAS starts the game's own program from
  your disc and hands it your level. Movement, collision, animation, camera,
  sound, HUD and effects are the game's code, not a copy of it. Runs can be
  recorded and turned into cutscene actors.
* **Your game disc**: choose your Sonic Adventure `.gdi`. Play mode doesn't work
  without it. SAS also loads the game's characters from it, with their textures
  and animations, for cutscenes. No game files ship with SAS; the
  manual's pictures were taken with a disc loaded.
* **SonicAdventureBlenderIO (SAIO)**: works alongside it, never needs it. SAS
  reads and writes SAIO's land entry surface flags, and play mode collides with
  SAIO-flagged geometry too.

**The manual** explains every panel and tool, with pictures: press *Manual* in the
SAS panel, or open `sonic_adventure_studio/manual/index.html` in a browser.

Only SA1 for now. Sonic Adventure 2 comes once SA1 support is stable.

Requires Blender 4.2 or newer (tested with 5.0, 5.2 and 5.3). Whatever runs the
game (play mode, *Play In The Game*, takes, sound effects) needs 64-bit Windows for
now: that is what its processor core is built for.

---

## Install

1. Take the zip from `dist/`, or build it:

   ```
   blender --factory-startup --command extension build --source-dir sonic_adventure_studio --output-dir dist
   ```

   or `python build.py` (any Python 3.11+), or `python build.py --blender <path to blender>`.

2. In Blender: *Edit → Preferences → Get Extensions → ▾ → Install from Disk…*
   and pick `dist/sonic_adventure_studio-0.5.0.zip`.

3. Sidebar → SAS → **Game Disc** → *Choose Game Disc*, and pick your `.gdi`.

4. Optional: in the add-on's preferences set **SA1 Decompilation** to your
   `sonic-adventure` checkout. Event export and import then default to its
   `events` folder.

Everything lives in the 3D viewport's sidebar (**N → SAS** tab), in the object
and material Properties tabs, and under *Add → Sonic Adventure*.

---

## Game disc

SAS reads Japan 1.007 (HDR-0001), US 1.005 (MK-51000) and Europe 1.003
(MK-51000-50) from a `.gdi` with its tracks beside it. It opens them read-only
and tells you when a disc is some other game or release. Only the US release
has been tested against a real disc; the other two use the decompilation's
addresses for them.

*Load Character* brings in Sonic, Super Sonic, Tails, Knuckles, Amy, Big, E-102
Gamma, Dr. Eggman or Tikal:

* an armature with the game's own skeleton, its joints welded as the game welds
  them, and its textures as materials;
* every animation of the character's action table that the game keeps in memory
  (70 for Sonic), as actions named after the decomp's symbols. Snowboard,
  minecart and stage-only animations sit in other files and are left out;
* the models the game swaps in (a spin, Tails flying, Knuckles gliding) on the
  same armature. Each action shows the right one by scaling the others' root
  bones to 0, so keep those keys when you edit an action;
* the head the game has them talk with, with all its mouth shapes and blinks as
  shape keys. Gamma and Eggman have none.

The characters look right in Solid view with *Color: Texture*, and best in
Material Preview, which also shows their shiny environment-mapped parts.

---

## Collision and surfaces

| Where | What |
|---|---|
| Object Properties → **SAS Collision** | **Collidable** toggle, a **Role**, a **Default Surface** and, for moving things, a **Motion** mode |
| Material Properties → **SAS Surface** | The material's surface type (or *Object Default*) |
| Sidebar → SAS → **Collision** | Mark/unmark the selection, new surface materials, split by surface, SAIO sync, surface legend |

Every face gets its surface from its material, or from the object's default.
Surface types are named SA1 flag sets:

| Surface | SA1 flags |
|---|---|
| Default, Grass, Stone, Metal, Wood | `WORLD_SOLID` |
| Dirt | solid + `WORLD_FOOTPRINTS` |
| Sand | solid + `WORLD_SAND` + footprints |
| Snow | solid + `WORLD_GRIP_LOW` + footprints |
| Ice | solid + `WORLD_GRIP_LEAST` |
| High Grip | solid + `WORLD_GRIP_HIGH` |
| Stairs | solid + `WORLD_NO_SLOPE` |
| Cling Wall | solid + `WORLD_CLING` (Lost World walls) |
| Speed Path | solid + steer downhill (0x800000) |
| Hurt | solid + `WORLD_HURTS` |
| Deflect | solid + `WORLD_DEFLECT` |
| Cannot Land | solid + 0x40 |
| Water | `WORLD_WATER` |
| Thick Liquid | `WORLD_THICK_LIQUID` |
| Pass Through | none |
| Custom Flags | any SA1 flags you tick |

The viewport overlay colours collidable faces by surface (sidebar toggle and
opacity).

**Roles** turn an object into one of the game's own objects for play mode:
Spring (launches along local +Z), Dash Panel (sends along local +Y), Ring,
Homing Target (the game's item box in the air, with 5 rings) and Checkpoint.
Player Start (faces local +Y) and Death Zone go into the level's own lists, and
a Trigger starts a cutscene or shows a message. Rings, springs and the rest are
drawn with the game's models while you play.

**Motion**: *Static* objects are built once; *Moving* ones (animated
transforms) carry the player; *Deforming* ones (modifiers, shape keys, rigs) are
rebuilt every step.

**Solid Sides**: *Auto* makes closed shapes solid from outside and open ones
from both sides.

**Detail**: the game tests up to 96 triangles at once and keeps 8,192 around the
player. Where your mesh is denser than that, SAS gives the game a simpler
version of that part and says so when play starts. The mesh itself isn't changed.

### With SAIO

* **SAS → SAIO** writes each object's surface flags into SAIO's land entry
  (`saio_land_entry.sf_*`), so SAIO's level export carries them.
* **SAIO → SAS** reads them back into SAS surfaces.
* With *Auto Sync* on, SAS pushes changes to SAIO as you edit.
* With *Use SAIO Flags* on, play mode also collides with geometry that only has
  SAIO flags (for levels imported with SAIO).

The flag mapping matches SAIO's own SA1 converter bit for bit (`WORLD_CLING`
is SAIO's *Tube Acceleration*, `WORLD_DEFLECT` its *Accelerate*,
`WORLD_THICK_LIQUID` its *Water Collision*, and so on). SAIO flags with no SA1
bit (fog, shadows, SA2 flags) are left alone.

---

## Play mode

Sidebar → SAS → **Play**. Choose your disc, pick a character (Sonic, Tails,
Knuckles, Amy, Gamma, Big or Super Sonic) and press **Play**. You start at the
Player Start, or at the 3D cursor.

| Input | Keyboard | Xbox pad (XInput, Windows) | The game's pad |
|---|---|---|---|
| Move | WASD / arrows | left stick | stick |
| Walk | hold Ctrl | push the stick less | |
| Jump | Space | A | A |
| Action | Shift or J, K | B, X | B, X |
| Y button | L | Y | Y |
| Turn the camera | Q / E | triggers | L / R |
| Back to the last checkpoint | R | Back | |
| Record on / off | Tab | LB | |
| Pause | P | Start | |
| HUD | H | | |
| Leave play mode | Esc | | |

**How it works**: SAS has a small SH-4 processor core (`game/native/sh4.c`), the
kind the Dreamcast has. It loads `1ST_READ.BIN` from your disc and runs it, 60
steps a second. The game loads its own files from the disc, and SAS answers for
the hardware: the pad, the disc drive, sound and video. Your level goes in as a
land table, a set file and death zones, the forms the game's own levels have.
SAS then reads back where the game puts the player, each joint of the model,
the objects and the camera, and shows them in Blender. The character's animation
is therefore the game's, blends included.

SAS changes the running game in three places: lives don't run out, Gamma's
clock doesn't either, and around very dense levels the game collects land from
less far away.

**Camera**: *Game (Viewport)* and *Game (Scene Camera)* follow the game's own
camera. With *Free* the view stays yours and the stick follows it.

**Recording**: Tab starts and stops a recording. *Bake Recording* keys it onto
the model as an action of its own, bones included; *Recording To Cutscene* adds
it as a cutscene actor with its path. *Bake Effects* also makes objects, with the
disc's textures, of what else the game drew: trails, afterimages, auras, shadows,
sparkles, rings. A recording doesn't keep faces or the parts the game bends point
by point (Tails' tails). A cutscene's take does.

**Upgrades**: the characters have all of theirs, from the Light Speed Shoes to the
Power Rod. Untick them under *Upgrades* to play without.

**Sound**: the game's own sound driver runs too, in a core for the sound chip's
processor, and what it makes of effects, music and voices is what you hear. Turn
it off or down under *Sound*.

**HUD and effects**: drawn from what the game sends its video chip: rings, time
and lives, shadows, dust, splashes, sparkles, trails, Super Sonic's aura. H hides
the HUD. *Use The Game's Colors* sets the scene to show colors as they are:
Blender's own choice, AgX, greys the glows out.

---

## Cutscenes

Sidebar → SAS → **Cutscenes**. A scene can hold many cutscenes, each one SA1
event (`evXXXX`).

**In five steps**

1. *Add Cutscene*, then *Set Up Scene*: 30 fps, so a frame is one of the event's
   steps, the game's 640×480, and colors as they are.
2. **Cast** → *Add Character*, at the 3D cursor: Sonic, Tails, Knuckles, Amy, Big,
   Gamma, Super Sonic, Eggman or Tikal. The first is the one the player controls,
   the others join it.
3. **Shots** → look at something in the 3D view and press *New Shot*. Go on in
   time, look from elsewhere and *Key Shot* to have the camera travel, or start
   another shot.
4. **Motion** → pick one of the character's motions and *Key Motion*. Move the
   character with ordinary keyframes.
5. **Timeline** → *Say* writes a line, *Find A Line* searches everything said in
   the game. Then **Play In The Game**.

**Play In The Game** gives your cutscene to the game's event code, with your
collidable ground, and shows what it does: its poses and blends, camera, text,
fades, faces, effects and sound. *From Here* starts at the current frame. Space
pauses, Esc stops.

**Bake A Take** has the game play it once more and keeps all of it as keyframes in
a collection of its own: actors with faces and tails, camera, effects, text and
sound. Render that (view it in Material Preview or Rendered). *Show Take* switches
between the take and your cutscene, which stays as it was.

**Motions** are keyframes on the character: *Motion*, *Play* (as made, looped, held or once),
*Speed* and *Blend* each have a key at every change, so they can be moved and
copied in the Dope Sheet like any others. *Add Your Action* takes an action you
animated; *Edit A Copy* starts one from the game's motion. Your own are exported as
motion data with the script.

**Lines**: *Say* takes a text, a voice of the disc's by number, or both. The mouth
is written for you, from how loud the voice is, in the letters the game uses for its
mouths (`CDE`: three ways of talking, `B`: a blink, `J`: a shout…). *Find A Line*
brings the game's voice, its text in each language, and the letters it has there.
The search knows the US disc's lines so far.

**Sounds**: *Get Sounds* (*Build Preview* does it as well) puts the voices, music and
effects of your commands on Blender's sequencer, from the disc, packed into the
.blend. The speaker button plays one. A sound file you choose yourself stays.

**Super Sonic**: go to a frame, pick a Sonic in the cast and press *Turn Super Here*.
From that step on the game has turned him super, aura and all, as its last story does.
Super Sonic is an actor of his own in the list, with his own motions. *Add Character*
has him super from the start.

**Coming and going**: *Appears* and *Leaves* say from which step to which an actor is
there. Blender's timeline shows it, too.

**Faces**: select a character and click one of the pictures in the *Face* panel, drawn
from the talking head on your disc: 21 for Sonic, 20 for Tails, Knuckles, Amy and
Tikal, 8 for Big. The game's own mouth code eases the head into it (*Ease*, in steps)
and holds it until the next face or line. *Back To Normal* goes back to the still
face. *Mix Faces* blends several with sliders, for renders only.

The rest of the panel:

* **Event**: number, description, length in steps (30 a second), the textures to
  load (PVM name + texlist), and C declarations kept for the script.
* **Camera**: shots (markers bound to cameras), one camera object, or camera
  commands only. SAS fits eased `event_camera_set_pos/ang/fov` moves within a
  tolerance and cuts at each shot. *Every N Steps* follows any rig or constraint.
* **Actors**: players already in the game (`event_get_player`), new players
  (`event_create_player`), what a Sonic is once super (`player_set_mode`), models (`event_place_actor`) and tasks made by a
  create function (`event_place_task`). Each actor's Blender object exports as
  nothing, its start transform, jumps to each keyframe (`event_set_pos/ang`),
  moves between keys (`event_move` / `event_move_turn`), runs between keys
  (`event_run_to`) or an exact path, one point a step (`event_play_path`).
* **Commands**: placed at a step on the timeline (*Move To Current Frame*,
  *Go To Command*). Categories:
  * Camera: position, angles, angle of view, look at a point or an actor, follow an actor
  * Actor: set position/angles, move, run to, turn to, play action, play motion,
    clear motions, look at, talk, face, ground mode, shadow
  * Text & sound: message (every language, Japanese written as Shift-JIS),
    close message, voice, sound effect, sound loops, music
  * Script: fade, hold, comment, Custom C
* **Build Preview** shows the commands without the game: the event camera (with
  look-at and follow as the game does them), motions as NLA strips, mouths, sounds,
  messages and fades. *Play In The Game* is the real thing.
* **Export**:
  * *Export Event Script* writes `evXXXX/script.c`, `script.h` and `head.c`
    in the decomp's style (an existing hand-written `script.c` is kept as
    `script.c.sas-backup`).
  * *Script To Text Editor* shows the script in Blender.
  * *Save/Load Cutscene JSON* keeps a cutscene outside the .blend
    (`"format": "sas-cutscene"`).
* **Import Event Script** reads a decomp `evXXXX/script.c` back into a
  cutscene, with empties for its actors and a preview. Every event in the
  decomp imports; calls SAS has no command for stay as *Custom C* at their
  step, and `if`/loops stay as Custom C blocks. Pick the US or Japanese
  version of scripts that differ by region.
* **Models From Disc**: with a game disc chosen, an imported event's actors get
  their models, its messages their words, and *Build Preview* plays the motions.
  *Load Models From Disc* does the same for a cutscene of your own, by the
  symbols its *Play Action* commands name. A character's own motions need only
  the disc; an event's own need the decomp's folder too, whose `config/` says
  where they are. Of the 1,354 motions the decomp's scripts play by name, 1,342
  are found. A script that turns Sonic super gets Super Sonic for the rest of it.
* **Custom C** runs in the game as well: SAS works out simple statements (calls of
  the game's functions, assignments, `if`s) and has the game do them. Of the 5,236
  lines in the decomp's events 18 can't run that way, and SAS names those it leaves
  out. *Time Custom C In The Game* measures how long each waits.

### Conventions

* SA (x, y, z) = Blender (x, −z, y), one unit each (SAIO's convention).
* The game runs its events at 30 steps a second, half of play mode's 60. Blender
  frames map to steps by the scene's frame rate (*Set Up Scene* sets 30 fps).
  Cutscenes made with SAS 0.3 or older counted 60; they are converted when you open
  them.
* Player models face −X (as SAIO imports them); objects and the player start
  face +Y for play mode.
* `event_set_ang` and `event_create_player` store a player's heading as
  `0x4000 - y`; SAS writes the `y` that gives back the heading you see in
  Blender.

### Limits

* Statements that wait on something other than steps (`event_voice_wait`,
  `event_wait_motions`, `event_run_wait`) are kept as Custom C. Until you press
  *Time Custom C In The Game*, steps after them may be off by that wait.
* A take's effects are mixed by Blender, which adds light where the video chip
  added screen colors. What is see-through and light can differ in brightness by a
  tenth; text, shadows and fades to black don't.
* Everything has been tested with the US disc (1.005). The Japanese and European
  releases use the decompilation's addresses for them, untested.
* Super Sonic and Tikal are in files that the real game has in memory only in some
  stages: the last boss's for both, and the past for Tikal. *Play In The Game* sees to
  that. An exported script has to run in those stages, and SAS says so when it exports.
* One level, one character and one act at a time in play mode: stage scripts,
  bosses and enemies aren't part of it.

---

## Development

```
blender -b --factory-startup --python-exit-code 1 --python tests/addon_test.py -- "<path to sonic-adventure>"
blender -b --factory-startup --python-exit-code 1 --python tests/disc_test.py -- <part> "<your .gdi>" "<path to sonic-adventure>"
blender -b --factory-startup --python-exit-code 1 --python tests/play_test.py -- "<your .gdi>" <part>
blender -b --factory-startup --python-exit-code 1 --python tests/cutscene_test.py -- "<your .gdi>" <part>
blender --factory-startup --python tests/ui_test.py
blender --factory-startup --enable-event-simulate --python tests/window_test.py -- "<your .gdi>" "<folder for pictures>" [cutscene]
python tests/demos_test.py "<your .gdi>"
```

* `demos_test.py` plays the six demos the game shows at its title screen, from
  the inputs recorded on the disc, on the game's own stages, and checks how long
  each runs and how many rings it ends with. If the emulated game went another
  way than the console's, those inputs would soon lead nowhere.
* `play_test.py` plays the characters on Blender geometry (parts `SONIC`,
  `TAILS`, `KNUCKLES`, `AMY`, `E102`, `BIG`, `SUPER_SONIC`), then `objects`, `rings`, `movers`,
  `walls`, `heavy`, `dense`, `loop`, `record` and `effects`. It checks the bones against
  what the game draws.
* `cutscene_test.py` builds cutscenes with the add-on's own buttons (`build`), checks
  the mouths (`faces`) and picked faces (`pick`), and has the game play one (`live`), bake it (`take`), show every
  character (`cast`) and turn Sonic super (`form`).
* `window_test.py` presses Play in a real window and plays with simulated keys. With
  `cutscene` it frames shots, writes lines, plays the cutscene and bakes a take.
* `addon_test.py` builds a level and a cutscene, exports and re-imports it,
  round-trips the decomp's `ev0001` and imports every decomp event.
* `disc_test.py` takes `characters`, `discs`, `events` or `survey` as its part
  and checks that the disc's files stay as they were.
* `ui_test.py` draws every panel, list and command editor in a real window. Set
  `SAS_GDI` to your `.gdi` to cover the disc panels too.

`tools/gen_disc_tables.py` rewrites `disc/sa1_tables.json`, the addresses SAS
reads a disc by, from the decomp, and `tools/gen_voice_lines.py` rewrites
`disc/voice_lines.json`, where the disc has the text of each voice.
`tools/build_native.bat` builds the processor cores with Visual Studio.

Licence: GPL-3.0-or-later, see `LICENSE`. The processor core's own notices are in
`sonic_adventure_studio/game/native/NOTICE.txt`. SAS is a fan-made tool and has no
connection to SEGA. Sonic the Hedgehog and Sonic Adventure belong to SEGA. You need
your own copy of the game.
