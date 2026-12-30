# SPDX-License-Identifier: GPL-3.0-or-later
"""Read an SA1 event script (events/evXXXX/script.c) into a cutscene.

Parsing is plain Python (parse_script) so it can be tested without Blender;
build_cutscene then makes the cutscene, its actors and stand-in objects.

The calls SAS knows become commands at the step they run (the sum of the
event_wait calls before them). Anything else, an if statement or a call SAS
has no command for, is kept word for word as a Custom C command, and the
file's own declarations (includes, externs, paths, tables) are kept in a
text block, so exporting the cutscene again gives a script that still
builds. Where a script has a Japanese and an international version, the
international one is read.
"""

import ast
import math
import os
import re

from ..core import sa1
from .calls import LEAD_IN, MESSAGE_CHANGE, MESSAGE_IN, MESSAGE_OUT

# --------------------------------------------------------------------------
# Lexing helpers
# --------------------------------------------------------------------------


def strip_comments(src):
    out = []
    i = 0
    n = len(src)
    while i < n:
        ch = src[i]
        if ch == '"' or ch == "'":
            q = ch
            j = i + 1
            while j < n and src[j] != q:
                if src[j] == "\\":
                    j += 1
                j += 1
            out.append(src[i:j + 1])
            i = j + 1
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append("\n" * src.count("\n", i, j) or " ")
            i = j
        elif src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _condition(expr, region):
    e = " ".join(expr.split())
    us = region != 'jp'
    table = {
        "REGION > REGION_JAPAN": us,
        "REGION >= REGION_US": us,
        "REGION <= REGION_JAPAN": not us,
        "REGION == REGION_JAPAN": not us,
        "REGION < REGION_US": not us,
        "0": False,
        "1": True,
    }
    return table.get(e, True)


def preprocess(src, region='us'):
    """Keep one branch of each #if; drop other directives."""
    out = []
    stack = []  # (parent_active, this_active, taken)
    active = True
    for line in src.split("\n"):
        s = line.strip()
        if s.startswith("#"):
            d = s[1:].strip()
            word = d.split(None, 1)[0] if d else ""
            rest = d[len(word):].strip()
            if word in ("if", "ifdef", "ifndef"):
                if word == "if":
                    cond = _condition(rest, region)
                elif word == "ifdef":
                    cond = rest == "NONMATCHING"
                else:
                    cond = True
                stack.append((active, active and cond, cond))
                active = active and cond
            elif word == "elif" and stack:
                parent, _this, taken = stack.pop()
                cond = (not taken) and _condition(rest, region)
                stack.append((parent, parent and cond, taken or cond))
                active = parent and cond
            elif word == "else" and stack:
                parent, _this, taken = stack.pop()
                stack.append((parent, parent and not taken, True))
                active = parent and not taken
            elif word == "endif" and stack:
                parent, _this, _taken = stack.pop()
                active = parent
            out.append("")
            continue
        out.append(line if active else "")
    return "\n".join(out)


def match_brace(text, i):
    """Index just past the brace block opening at text[i] == '{'."""
    depth = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == '"' or ch == "'":
            q = ch
            i += 1
            while i < n and text[i] != q:
                if text[i] == "\\":
                    i += 1
                i += 1
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def split_statements(body):
    out = []
    i = 0
    n = len(body)
    start = 0
    paren = 0
    while i < n:
        ch = body[i]
        if ch == '"' or ch == "'":
            q = ch
            i += 1
            while i < n and body[i] != q:
                if body[i] == "\\":
                    i += 1
                i += 1
        elif ch == "(":
            paren += 1
        elif ch == ")":
            paren -= 1
        elif ch == ";" and paren == 0:
            out.append(body[start:i + 1].strip())
            start = i + 1
        elif ch == "{" and paren == 0:
            j = match_brace(body, i)
            rest = body[j:].lstrip()
            head = body[start:i].strip()
            if rest.startswith("else"):
                i = j
                continue
            if head.startswith("do") and rest.startswith("while"):
                i = j
                continue
            if head.endswith("=") or head.endswith(","):
                # an initializer, part of a declaration that ends with ;
                i = j
                continue
            out.append(body[start:j].strip())
            start = j
            i = j
            continue
        i += 1
    tail = body[start:].strip()
    if tail:
        out.append(tail)
    return [s for s in out if s and s != ";"]


def split_args(text):
    out = []
    depth = 0
    cur = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == '"' or ch == "'":
            q = ch
            j = i + 1
            while j < n and text[j] != q:
                if text[j] == "\\":
                    j += 1
                j += 1
            cur.append(text[i:j + 1])
            i = j + 1
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    last = "".join(cur).strip()
    if last or out:
        out.append(last)
    return out


_ESC = {"n": 10, "t": 9, "r": 13, "a": 7, "b": 8, "f": 12, "v": 11, "\\": 92, '"': 34, "'": 39, "?": 63}


def c_string_bytes(expr):
    """Bytes of a C string literal (adjacent literals joined), or None."""
    expr = expr.strip()
    if not expr.startswith('"'):
        return None
    data = bytearray()
    i = 0
    n = len(expr)
    while i < n:
        while i < n and expr[i] in " \t\n":
            i += 1
        if i >= n:
            break
        if expr[i] != '"':
            return None
        i += 1
        while i < n and expr[i] != '"':
            ch = expr[i]
            if ch == "\\" and i + 1 < n:
                e = expr[i + 1]
                if e == "x":
                    j = i + 2
                    while j < n and expr[j] in "0123456789abcdefABCDEF":
                        j += 1
                    data.append(int(expr[i + 2:j] or "0", 16) & 0xFF)
                    i = j
                    continue
                if e in "01234567":
                    j = i + 1
                    while j < n and j < i + 4 and expr[j] in "01234567":
                        j += 1
                    data.append(int(expr[i + 1:j], 8) & 0xFF)
                    i = j
                    continue
                data.append(_ESC.get(e, ord(e) & 0xFF))
                i += 2
                continue
            data.extend(ch.encode("latin-1", errors="replace"))
            i += 1
        i += 1
    return bytes(data)


_NUM_SUFFIX = re.compile(r"(?<![\w.])((?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?)[fF]\b")
_CASTS = re.compile(r"\(\s*(?:Angle|Float|float|double|int|Sint8|Sint16|Sint32|Uint8|Uint16|Uint32|Bool)\s*\)")
_NAMED = {
    "EVENT_FADE_STILL": "1e-32",
    "NULL": "0",
    "TRUE": "1",
    "FALSE": "0",
}


def num(expr):
    """Evaluate a constant C number expression; raises ValueError."""
    e = expr.strip()
    e = _CASTS.sub("", e)
    for k, v in _NAMED.items():
        e = re.sub(r"\b%s\b" % k, v, e)
    e = _NUM_SUFFIX.sub(r"\1", e)
    e = re.sub(r"\b(0[xX][0-9a-fA-F]+|\d+)[uUlL]+\b", r"\1", e)
    e = e.replace("NJM_DEG_ANG", "_deg").replace("DEGREES_TO_ANGLE", "_deg")
    try:
        tree = ast.parse(e, mode="eval")
    except SyntaxError:
        raise ValueError(expr)

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            v = ev(node.operand)
            return -v if isinstance(node.op, ast.USub) else v
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            a, b = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            if isinstance(node.op, ast.Mult):
                return a * b
            if b == 0:
                raise ValueError(expr)
            return a / b
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_deg"
                and len(node.args) == 1):
            return ev(node.args[0]) * 65536.0 / 360.0
        raise ValueError(expr)

    return ev(tree)


def angle(expr):
    return int(round(num(expr))) & 0xFFFF


# --------------------------------------------------------------------------
# The parse result
# --------------------------------------------------------------------------

class ParsedActor:
    def __init__(self, key, name, kind):
        self.key = key
        self.name = name
        self.kind = kind
        self.player_index = 0
        self.character = 'SONIC'
        self.create_symbol = ""
        self.spawn_step = 0
        self.despawn_step = -1
        self.spawned = False
        self.pos = None        # first known SA position
        self.ang = None        # first known task angles
        self.slot = ""


class ParsedCommand:
    def __init__(self, step, type, **values):
        self.step = step
        self.type = type
        self.values = values


class ParsedEvent:
    def __init__(self):
        self.event_id = 0
        self.description = ""
        self.length = 1
        self.actors = {}
        self.actor_order = []
        self.commands = []
        self.textures = []
        self.declarations = ""
        self.locals = []
        self.take_control = False
        self.reset_player = False
        self.sound_bank = ""
        self.sound_slots = 0
        self.warnings = []
        self.statements = 0
        self.custom = 0
        self.lead_in = 1


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------

CALL = re.compile(r"^(?:(?P<lhs>[A-Za-z_]\w*)\s*=\s*)?(?P<fn>[A-Za-z_]\w*)\s*\((?P<args>.*)\)\s*;$", re.S)
PLAYER = re.compile(r"^event_get_player\(\s*(\d+)\s*\)$")
FN_ALIAS = re.compile(r"^([A-Za-z_]\w*)\s*=\s*(event_\w+|stream_\w+)\s*;$")
SLOT_DECL = re.compile(r"^\s*static\s+struct\s+task\s*\*\s*([A-Za-z_]\w*)\s*(?:=\s*NULL\s*)?;\s*$", re.M)
TEXTURES = re.compile(r"struct\s+texture_pvm\s+(\w+)_textures\s*\[\s*\]\s*=\s*\{(.*?)\};", re.S)
TEXTURE_ROW = re.compile(r"\{\s*\"([^\"]*)\"\s*,\s*&\s*(\w+)\s*\}")
FADE_CREATE = "event_fade_create"

PREAMBLE = {"event_camera_take", "event_pads_off", "event_take_control", "sound_load_file", "event_reset_player",
            "event_sound_init"}

#: whose player a step function makes. Super Sonic is a Sonic that the script turns super
STEP_FUNCTIONS = {c[2]: c[0] for c in reversed(sa1.CHARACTERS)}
GO_SUPER = re.compile(r"(?:if\s*\(!\(player_get\(0\)->upgrades\s*&\s*PLAYER_SONIC_SUPER\)\)\s*\{\s*)?"
                      r"player_set_mode\(\s*(\d+)\s*,\s*PLAYER_MODE_SUPER\s*\)\s*;\s*\}?")
#: a character's name in the name of a motion or texlist
OWNER = re.compile(r"(?:^|_)(%s)(?=_)" % "|".join(sorted({c[2].split("_")[0] for c in sa1.CHARACTERS})))
STORY = re.compile(r"\b(Sonic|Tails|Knuckles|Amy|Big|E-102)'s? story\b")
OWNERS = {c[2].split("_")[0]: c[0] for c in reversed(sa1.CHARACTERS)}


def _header_description(src, ev):
    m = re.match(r"\s*/\*(.*?)\*/", src, re.S)
    if not m:
        return ""
    text = " ".join(line.strip(" *") for line in m.group(1).splitlines()).strip()
    text = re.sub(r"^%s\s*:\s*" % re.escape(ev.upper()), "", text, flags=re.I)
    return text[:200]


def _find_script(text, ev):
    m = re.search(r"\bvoid\s+%s_script\s*\(\s*int\s+\w+\s*\)\s*\{" % re.escape(ev), text)
    if not m:
        return None
    start = m.end() - 1
    end = match_brace(text, start)
    return m.start(), start, end


def _remove_functions(raw, ev):
    """The file without its script function(s) and texture table."""
    out = raw
    while True:
        found = _find_script(out, ev)
        if not found:
            break
        s, b, e = found
        # take a comment right above it along
        out = out[:s] + out[e:]
    out = TEXTURES.sub("", out)
    return out


def _function(text, name):
    """(start, brace, end) of a function without parameters, or None."""
    m = re.search(r"\bstatic\s+void\s+%s\s*\(\s*void\s*\)\s*\{" % re.escape(name), text)
    return (m.start(), m.end() - 1, match_brace(text, m.end() - 1)) if m else None


def _function_body(text, name):
    found = _function(text, name)
    return text[found[1] + 1:found[2] - 1] if found else None


def _remove_text_thread(text, ev):
    """What SAS wrote to show the messages on a thread of their own: it writes that anew."""
    name = ev + "_text"
    if _function(text, name + "_run") is None:
        return text
    for part in ("_run", "_destroy"):
        found = _function(text, name + part)
        if found:
            text = text[:found[0]] + text[found[2]:]
    text = re.sub(r"\bstruct\s+%s_data\s*\{.*?\};" % re.escape(name), "", text, flags=re.S)
    return re.sub(r"^\s*static\s+struct\s+thread\s*\*\s*%s\s*=\s*NULL\s*;\s*$" % re.escape(name), "", text, flags=re.M)


FACE_TABLE = r"\bstatic\s+struct\s+event_mouth_key\s+(%s_face_\d+)\s*\[\s*\]\s*=\s*\{(.*?)\}\s*;"


def _read_faces(text, ev):
    """{name: [(steps, shape)]} of the faces SAS wrote, without the empty key at the end."""
    out = {}
    for name, rows in re.findall(FACE_TABLE % re.escape(ev), text, re.S):
        keys = [(int(a), int(b)) for a, b in re.findall(r"\{\s*(\d+)\s*,\s*(\d+)\s*\}", rows + "}")]
        out[name] = [k for k in keys if k[0]]
    return out


def _remove_faces(text, ev):
    """The faces, and the function that puts them on: SAS writes those anew."""
    m = re.search(r"\bstatic\s+void\s+%s_face\s*\([^)]*\)\s*\{" % re.escape(ev), text)
    if m:
        text = text[:m.start()] + text[match_brace(text, m.end() - 1):]
    return re.sub(FACE_TABLE % re.escape(ev), "", text, flags=re.S)


def _plain_texlists(code):
    """code with the texlists that some events declare as arrays, to match the original's bytes, as what they are."""
    for name in set(re.findall(r"\bextern NJS_TEXLIST (\w+)\[\];", code)):
        code = re.sub(r"\bextern NJS_TEXLIST %s\[\];" % name, "extern NJS_TEXLIST \0;", code)
        code = re.sub(r"(?<![&\w])%s\b(?!\s*\[)" % name, "&" + name, code).replace("\0", name)
    return code


def parse_script(path, region='us', voice_steps=None):
    with open(path, "rb") as fh:
        raw = fh.read().decode("utf-8", errors="replace")
    folder = os.path.basename(os.path.dirname(os.path.abspath(path)))
    pe = ParsedEvent()
    m = re.match(r"ev([0-9a-fA-F]{4})$", folder)
    ev = folder.lower() if m else None
    if ev is None:
        m = re.search(r"\bvoid\s+(ev[0-9a-fA-F]{4})_script\s*\(", raw)
        ev = m.group(1).lower() if m else "ev0000"
    pe.event_id = int(ev[2:], 16)
    pe.description = _header_description(raw, ev)

    bare = _plain_texlists(strip_comments(raw))
    code = preprocess(bare, region)
    found = _find_script(code, ev)
    if not found:
        raise ValueError("%s has no %s_script(int phase)" % (path, ev))
    _s, b, e = found
    body = code[b + 1:e - 1]

    # texture table
    tm = TEXTURES.search(code)
    if tm:
        pe.textures = TEXTURE_ROW.findall(tm.group(2))

    # task slots declared by the file
    slots = SLOT_DECL.findall(code)

    # everything else at file scope stays as declarations, with its #ifs
    decl = _remove_functions(bare, ev)
    decl = _remove_faces(_remove_text_thread(SLOT_DECL.sub("", decl), ev), ev)
    decl = re.sub(r"^\s*#include\s+\"%s/script\.h\"\s*$" % re.escape(ev), "", decl, flags=re.M)
    decl = re.sub(r"\n{3,}", "\n\n", decl).strip()
    pe.declarations = decl + "\n" if decl else ""

    # the PLAY case
    m = re.search(r"\bcase\s+EVENT_PLAY\s*:", body)
    if not m:
        raise ValueError("%s_script has no case EVENT_PLAY" % ev)
    m2 = re.search(r"\bcase\s+EVENT_(?:END|UNLOAD)\s*:", body[m.end():])
    play = body[m.end():m.end() + m2.start()] if m2 else body[m.end():]
    head = body[:body.find("switch")] if "switch" in body else ""
    for stmt in split_statements(head):
        if stmt.endswith(";") and "(" not in stmt.split("=")[0]:
            pe.locals.append(stmt)

    own_texts = _function_body(code, ev + "_text_run")
    reader = _Reader(pe, ev, slots, voice_steps)
    reader.faces = _read_faces(code, ev)
    reader.has_lead_in = LEAD_IN in " ".join(raw.replace("*", " ").split())
    reader.read(play)
    if own_texts is not None:
        reader.read_texts(own_texts)
    return pe


class _Reader:
    def __init__(self, pe, ev, slots, voice_steps=None):
        self.pe = pe
        self.ev = ev
        self.slots = set(slots)
        self.aliases = {}
        self.step = 0
        self.preamble = True
        self.waited_one = False
        self.voice_steps = voice_steps  # voice -> how many steps it takes
        self.voice_end = 0
        self.shown = False  # the message window
        self.has_lead_in = False
        self.voice_warned = False
        self.fade_slots = set()
        self.faces = {}  # the mouth scripts SAS wrote for its faces
        self.forms = {}  # player -> who it is since it went super
        self.last = {}   # an actor's key -> where the script last put it: (pos, ang)
        for s in slots:
            self.slot_actor(s)

    # ---------------------------------------------------------------- actors

    def slot_actor(self, slot):
        pe = self.pe
        key = ("SLOT", slot)
        a = pe.actors.get(key)
        if a is None:
            prefix = self.ev + "_"
            name = slot[len(prefix):] if slot.startswith(prefix) else slot
            a = ParsedActor(key, name, 'TASK')
            a.slot = slot
            pe.actors[key] = a
            pe.actor_order.append(key)
        return a

    def go_super(self, n):
        a = self.player_actor(n)
        if self.step <= a.spawn_step + 1:
            # super from the start: he is Super Sonic
            a.character = 'SUPER_SONIC'
            if a.kind == 'NEW_PLAYER':
                a.name = "super_sonic"
            # the rest of the wait before step 0 comes after it
            self.has_lead_in = self.step == 0 and self.pe.lead_in > 1
            return
        form = ParsedActor(("SUPER", n), "super_sonic" if not self.forms else "super_sonic%d" % n, 'SUPER')
        form.player_index, form.character = n, 'SUPER_SONIC'
        form.spawned, form.spawn_step = True, self.step
        form.pos, form.ang = self.last.get(a.key, (a.pos, a.ang))
        self.pe.actors[form.key] = self.forms[n] = form
        self.pe.actor_order.append(form.key)

    def player_actor(self, n):
        pe = self.pe
        if n in self.forms:
            return self.forms[n]
        key = ("PLAYER", n)
        a = pe.actors.get(key)
        if a is None:
            a = ParsedActor(key, "player%d" % n, 'PLAYER')
            a.player_index = n
            pe.actors[key] = a
            pe.actor_order.append(key)
        return a

    def task(self, expr):
        e = expr.strip()
        m = PLAYER.match(e)
        if m:
            return self.player_actor(int(m.group(1)))
        name = e.lstrip("&").strip()
        if name in self.slots:
            return self.slot_actor(name)
        return None

    # -------------------------------------------------------------- commands

    def add(self, type, **values):
        self.pe.commands.append(ParsedCommand(self.step, type, **values))

    def custom(self, stmt, note=""):
        self.pe.custom += 1
        holds = 0
        if re.match(r"^event_voice_wait\(\s*\)\s*;$", stmt) and self.voice_steps is not None:
            holds = max(0, self.voice_end - self.step)
        elif re.search(r"\bevent_(?:wait|message_wait|voice_wait|run_wait|wait_motions|wait_paths|camera_wait_path)\b", stmt):
            self.pe.warnings.append("Step %d: a wait SAS can't time is kept as Custom C" % self.step)
        for alias, real in self.aliases.items():
            stmt = re.sub(r"\b%s\s*\(" % re.escape(alias), real + "(", stmt)
        self.add('CUSTOM', code=stmt, note=note, duration=holds)
        self.step += holds

    def read(self, text):
        for stmt in split_statements(text):
            self.pe.statements += 1
            try:
                self.statement(stmt)
            except (ValueError, IndexError, KeyError) as exc:
                self.custom(stmt, "not read: %s" % exc)
        self.pe.length = max(1, self.step)
        self.who_is_there()

    def who_is_there(self):
        """The players a script finds in the level are whom it gives motions of. Without any, the first is whose story it
        is of, by what the script says of itself."""
        story = STORY.search(self.pe.description)
        for a in self.pe.actors.values():
            if a.kind != 'PLAYER' or a.character != 'SONIC':
                continue
            said = [n for c in self.pe.commands if c.values.get("actor") == a.name
                    for k in ("symbol", "texlist") for n in OWNER.findall(c.values.get(k, ""))]
            if said:
                a.character = OWNERS[max(said, key=said.count)]
            elif story and a.player_index == 0:
                a.character = OWNERS[story.group(1).lower().replace("-", "")]

    def read_texts(self, body):
        """The messages of a script of SAS's that shows them on a thread of their own."""
        self.step, self.shown, self.preamble = 0, False, False
        for stmt in split_statements(body):
            m = CALL.match(stmt)
            if m and m.group("fn") in ("event_wait", "event_message_show", "event_message_close"):
                self.statement(stmt)
        self.pe.commands.sort(key=lambda c: c.step)

    def statement(self, stmt):
        if stmt in ("break;", "return;"):
            return
        if re.match(r"^\(\s*void\s*\)\s*[A-Za-z_]\w*\s*;$", stmt):
            return  # a discarded read the original keeps for its registers
        m = FN_ALIAS.match(stmt)
        if m:
            self.aliases[m.group(1)] = m.group(2)
            return
        m = re.match(r"^EVENT_KILL\(\s*(\w+)\s*\)\s*;$", stmt)
        if m:
            self.kill_slot(m.group(1), stmt)
            return
        m = GO_SUPER.fullmatch(stmt)
        if m:
            self.go_super(int(m.group(1)))
            return
        m = CALL.match(stmt)
        if not m or "{" in stmt:
            self.custom(stmt)
            return
        fn = self.aliases.get(m.group("fn"), m.group("fn"))
        lhs = m.group("lhs")
        args = split_args(m.group("args"))
        if fn == self.ev + "_face" and not lhs and len(args) == 3:
            if self.face(args) is False:
                self.custom(stmt)
            return
        if lhs == self.ev + "_text" and fn == "thread_create_child":
            return  # its messages are read from the thread's own function
        if lhs:
            if fn == FADE_CREATE and len(args) == 5:
                self.fade(lhs, args, stmt)
            else:
                self.custom(stmt)
            self.preamble = False
            return
        if self.waited_one and self.has_lead_in and fn == "event_wait":
            self.has_lead_in = False
            self.pe.lead_in += int(num(args[0]))
            return
        if self.preamble or self.has_lead_in:
            if fn in PREAMBLE or (fn == "event_wait" and not self.waited_one and args == ["1"]):
                if self.handle_preamble(fn, args):
                    return
            self.preamble = False
        handler = getattr(self, "c_" + fn, None)
        if handler is None:
            self.custom(stmt)
            return
        if handler(args) is False:
            self.custom(stmt)

    def handle_preamble(self, fn, args):
        pe = self.pe
        if fn in ("event_camera_take", "event_pads_off", "event_take_control"):
            pe.take_control = True
        elif fn == "sound_load_file":
            b = c_string_bytes(args[0])
            if b is None:
                return False
            pe.sound_bank = b.decode("latin-1")
        elif fn == "event_reset_player":
            if args != ["0"]:
                return False
            pe.reset_player = True
        elif fn == "event_sound_init":
            pe.sound_slots = int(num(args[0]))
        elif fn == "event_wait":
            self.waited_one = True
            pe.lead_in = 1
        return True

    def kill_slot(self, slot, stmt):
        a = self.slot_actor(slot) if slot in self.slots else None
        if slot in self.fade_slots and slot == "%s_fade" % self.ev:
            self.add('FADE', fade_mode='CLEAR')
            return
        if a is None or a.despawn_step >= 0:
            self.custom(stmt)
            return
        a.despawn_step = self.step

    def fade(self, lhs, args, stmt):
        speed, alpha, r, g, b = (num(x) for x in args)
        own = "%s_fade" % self.ev
        mode = None
        duration = 0
        if speed != 0:
            exact = 1.0 / abs(speed)
            duration = int(round(exact))
            if abs(exact - duration) > 0.01 or duration > 100000:
                duration = -1
        # only fades SAS writes the same way become Fade commands
        if speed > 0 and alpha == 0.0 and duration > 0:
            mode = 'IN'
        elif speed < 0 and alpha == 1.0 and duration > 0:
            mode = 'OUT'
        elif speed == 0 and alpha == 1.0:
            mode = 'HOLD'
        if lhs != own or mode is None:
            self.custom(stmt)
            return
        self.fade_slots.add(lhs)
        self.slots.discard(lhs)
        self.pe.actors.pop(("SLOT", lhs), None)
        if ("SLOT", lhs) in self.pe.actor_order:
            self.pe.actor_order.remove(("SLOT", lhs))
        self.add('FADE', fade_mode=mode, duration=duration, color=(r, g, b))

    # ------------------------------------------------------------ the calls

    def c_event_wait(self, args):
        self.step += int(num(args[0]))

    def c_event_camera_set_pos(self, args):
        e, n = sa1.C_EASE.get(args[0].strip()), int(num(args[1]))
        if e is None:
            return False
        p = tuple(num(x) for x in args[2:5])
        self.add('CAMERA_POS', ease=e, duration=n, vec=tuple(sa1.to_blender(p)))

    def c_event_camera_set_ang(self, args):
        e, n = sa1.C_EASE.get(args[0].strip()), int(num(args[1]))
        if e is None:
            return False
        a = tuple(sa1.ang_to_rad(angle(x)) for x in args[2:5])
        self.add('CAMERA_ANG', ease=e, duration=n, sa_angles=a)

    def c_event_camera_set_fov(self, args):
        e, n = sa1.C_EASE.get(args[0].strip()), int(num(args[1]))
        if e is None:
            return False
        self.add('CAMERA_FOV', ease=e, duration=n, fov=angle(args[2]) * sa1.TAU / sa1.ANGLE_TURN)

    def c_event_camera_look_at(self, args):
        e, n = sa1.C_EASE.get(args[0].strip()), int(num(args[1]))
        if e is None:
            return False
        p = tuple(num(x) for x in args[2:5])
        self.add('CAMERA_LOOK_AT', ease=e, duration=n, vec=tuple(sa1.to_blender(p)),
                 roll=sa1.ang_to_rad(angle(args[5])))

    def c_event_camera_look_at_task(self, args):
        e, n = sa1.C_EASE.get(args[0].strip()), int(num(args[1]))
        a = self.task(args[2])
        if e is None or a is None:
            return False
        self.add('CAMERA_LOOK_ACTOR', actor=a.name, ease=e, duration=n,
                 offset=tuple(num(x) for x in args[3:6]), roll=sa1.ang_to_rad(angle(args[6])))

    def c_event_camera_look_clear(self, args):
        self.add('CAMERA_LOOK_CLEAR')

    def _follow(self, args, mode):
        a = self.task(args[0])
        if a is None:
            return False
        self.add('CAMERA_FOLLOW', actor=a.name, follow_mode=mode)

    def c_event_camera_follow(self, args):
        return self._follow(args, 'FOLLOW')

    def c_event_camera_follow_heading(self, args):
        return self._follow(args, 'HEADING')

    def c_event_camera_follow_local(self, args):
        return self._follow(args, 'LOCAL')

    def c_event_camera_follow_clear(self, args):
        self.add('CAMERA_FOLLOW_CLEAR')

    def c_event_place_actor(self, args):
        return self._place(args[0], tuple(num(x) for x in args[1:4]), tuple(angle(x) for x in args[4:7]), 'ACTOR')

    def c_event_place_task(self, args):
        a = self._place(args[0], tuple(num(x) for x in args[2:5]), tuple(angle(x) for x in args[5:8]), 'TASK',
                        args[1].strip())
        return a

    def _place(self, slot_expr, pos, ang, kind, create=""):
        slot = slot_expr.strip().lstrip("&").strip()
        if slot not in self.slots:
            return False
        a = self.slot_actor(slot)
        if a.spawned:
            return False
        a.kind = kind
        a.create_symbol = create
        a.spawned = True
        a.spawn_step = self.step
        a.pos, a.ang = pos, ang
        return None

    def c_event_create_player(self, args):
        n = int(num(args[0]))
        a = self.player_actor(n)
        if a.spawned:
            return False
        a.kind = 'NEW_PLAYER'
        a.character = STEP_FUNCTIONS.get(args[1].strip(), 'SONIC')
        a.name = sa1.CHARACTER_BY_KEY[a.character][1].lower().replace(" ", "_")
        a.spawned = True
        a.spawn_step = self.step
        a.pos = tuple(num(x) for x in args[2:5])
        x, y, z = (angle(v) for v in args[5:8])
        a.ang = (x, sa1.set_ang_y(y), z)

    def c_event_kill_task(self, args):
        slot = args[0].strip().lstrip("&").strip()
        a = self.slot_actor(slot) if slot in self.slots else None
        if a is None or a.despawn_step >= 0:
            return False
        a.despawn_step = self.step

    def c_event_kill_player(self, args):
        a = self.player_actor(int(num(args[0])))
        if a.kind != 'NEW_PLAYER' or a.despawn_step >= 0:
            return False
        a.despawn_step = self.step

    def _actor_cmd(self, args, type, **values):
        a = self.task(args[0])
        if a is None:
            return False
        self.add(type, actor=a.name, **values)
        return a

    def c_event_set_pos(self, args):
        p = tuple(num(x) for x in args[1:4])
        a = self._actor_cmd(args, 'SET_POS', vec=tuple(sa1.to_blender(p)))
        if a is False:
            return False
        self.last[a.key] = p, self.last.get(a.key, (None, a.ang))[1]
        if a.pos is None:
            a.pos = p

    def c_event_set_ang(self, args):
        x, y, z = (angle(v) for v in args[1:4])
        task_ang = (x, sa1.set_ang_y(y), z)
        a = self._actor_cmd(args, 'SET_ANG', sa_angles=tuple(sa1.ang_to_rad(v) for v in task_ang))
        if a is False:
            return False
        self.last[a.key] = self.last.get(a.key, (a.pos, None))[0], task_ang
        if a.ang is None:
            a.ang = task_ang

    def c_event_set_flags(self, args):
        f = " ".join(args[1].split())
        ground = {"EVENT_GROUND": 'GROUND', "EVENT_GROUND | EVENT_SLOPE": 'SLOPE',
                  "EVENT_SLOPE | EVENT_GROUND": 'SLOPE', "EVENT_IGNORE_GROUND": 'IGNORE', "0": 'IGNORE',
                  "1": 'GROUND', "3": 'SLOPE'}.get(f)
        if ground is None:
            return False
        return self._actor_cmd(args, 'SET_GROUND', ground=ground) and None

    def c_event_set_shadow(self, args):
        return self._actor_cmd(args, 'SET_SHADOW', fvalue=num(args[1])) and None

    def c_event_move(self, args):
        p = tuple(num(x) for x in args[1:4])
        q = tuple(num(x) for x in args[4:7])
        a = self._actor_cmd(args, 'MOVE', vec=tuple(sa1.to_blender(p)), vec2=tuple(sa1.to_blender(q)),
                            duration=int(num(args[7])))
        if a is False:
            return False
        self.last[a.key] = q, self.last.get(a.key, (None, a.ang))[1]
        return None

    def c_event_run_to(self, args):
        p = tuple(num(x) for x in args[1:4])
        return self._actor_cmd(args, 'RUN_TO', vec=tuple(sa1.to_blender(p))) and None

    def c_event_turn_to(self, args):
        return self._actor_cmd(args, 'TURN_TO', sa_angles=(0.0, sa1.ang_to_rad(angle(args[1])), 0.0)) and None

    def _flags(self, text):
        t = " ".join(text.split())
        if t in ("0", ""):
            return False
        if t in ("EVENT_REPEAT", "1"):
            return True
        raise ValueError("flags %s" % t)

    def c_event_play_action(self, args):
        if not (args[1].strip().startswith("&") and args[2].strip().startswith("&")):
            return False
        return self._actor_cmd(args, 'PLAY_ACTION', symbol=args[1].strip()[1:].strip(),
                               texlist=args[2].strip()[1:].strip(), speed=num(args[3]),
                               flags_repeat=self._flags(args[4]), blend=int(num(args[5]))) and None

    def c_event_play_motion(self, args):
        if not all(args[i].strip().startswith("&") for i in (1, 2, 3)):
            return False
        return self._actor_cmd(args, 'PLAY_MOTION', symbol2=args[1].strip()[1:].strip(),
                               symbol=args[2].strip()[1:].strip(), texlist=args[3].strip()[1:].strip(),
                               speed=num(args[4]), flags_repeat=self._flags(args[5]),
                               blend=int(num(args[6]))) and None

    def c_event_clear_motions(self, args):
        return self._actor_cmd(args, 'CLEAR_MOTIONS') and None

    def c_event_look_at(self, args):
        p = tuple(num(x) for x in args[1:4])
        return self._actor_cmd(args, 'LOOK_AT', vec=tuple(sa1.to_blender(p))) and None

    def c_event_look_at_task(self, args):
        t = self.task(args[1])
        if t is None:
            return False
        return self._actor_cmd(args, 'LOOK_ACTOR', target_actor=t.name,
                               offset=tuple(num(x) for x in args[2:5])) and None

    def c_event_look_clear(self, args):
        return self._actor_cmd(args, 'LOOK_CLEAR') and None

    def c_event_talk_start(self, args):
        b = c_string_bytes(args[1])
        if b is not None:
            return self._actor_cmd(args, 'TALK_START', mouth=b.decode("latin-1")) and None
        if not re.match(r"^[A-Za-z_]\w*$", args[1].strip()):
            return False
        return self._actor_cmd(args, 'TALK_START', text_symbol=args[1].strip()) and None

    def face(self, args):
        if args[1].strip() == "NULL":
            return True  # it makes way for the talk after it: SAS writes it anew
        keys = self.faces.get(args[1].strip())
        if not keys:
            return False
        steps, shape = keys[0]
        return self._actor_cmd(args, 'FACE', ivalue=shape, duration=0 if args[2].strip() != "0" else steps) and None

    def c_event_talk_stop(self, args):
        return self._actor_cmd(args, 'TALK_STOP') and None

    def _message(self, expr):
        b = c_string_bytes(expr)
        if b is not None:
            align, text = sa1.read_message(b.decode("latin-1"))
            return dict(text_english=text, align=align)
        return dict(text_symbol=expr.strip())

    def _show(self, expr):
        """A message. Returns the steps it holds the script for while it fades in."""
        self.add('MESSAGE', **self._message(expr))
        steps = MESSAGE_CHANGE if self.shown else MESSAGE_IN
        self.shown = True
        return steps

    def c_event_message_show(self, args):
        self.step += self._show(args[0])

    def c_event_message_wait(self, args):
        self.step += max(int(num(args[0])), self._show(args[1]))

    def c_event_message_close(self, args):
        self.add('MESSAGE_CLOSE')
        self.step += MESSAGE_OUT if self.shown else 0
        self.shown = False

    def c_event_voice_play(self, args):
        number = int(num(args[0]))
        self.step = max(self.step, self.voice_end)
        self.add('VOICE', ivalue=number, after_voice=True)
        if self.voice_steps is not None:
            self.voice_end = self.step + (self.voice_steps(number) or 0)
        elif not self.voice_warned:
            self.voice_warned = True
            self.pe.warnings.append("Without the game disc SAS can't tell how long the voices are: lines after a voice play too early")

    def c_event_sound_play(self, args):
        se, v, p, pi = (int(num(x)) for x in args[:4])
        self.add('SOUND', ivalue=se, ivalue2=v, ivalue3=p, ivalue4=pi)

    def c_event_sound_start(self, args):
        slot, se, steps = (int(num(x)) for x in args[:3])
        self.add('SOUND_START', ivalue=se, ivalue3=slot, duration=steps)

    def c_event_sound_fade_volume(self, args):
        slot, vol, steps = (int(num(x)) for x in args[:3])
        self.add('SOUND_VOLUME', ivalue2=vol, ivalue3=slot, duration=steps)

    def c_event_sound_stop(self, args):
        self.add('SOUND_STOP', ivalue3=int(num(args[0])))

    def c_stream_request_music(self, args):
        m = args[0].strip()
        if m not in sa1.MUSIC_IDS:
            return False
        self.add('MUSIC', music=m)


# --------------------------------------------------------------------------
# Building the cutscene in Blender
# --------------------------------------------------------------------------

def build_cutscene(context, pe, make_objects=True, collection_name=None):
    import bpy

    from .props import STEPS_VERSION

    scene = context.scene
    scale = scene.sas.unit_scale
    cs = scene.sas.cutscenes.add()
    cs.made_with = STEPS_VERSION
    ev = "ev%04x" % pe.event_id
    cs.name = ev.upper() + (": " + pe.description[:40] if pe.description else "")
    cs.event_id = pe.event_id
    cs.description = pe.description
    cs.length = pe.length
    cs.camera_source = 'NONE'
    cs.take_control = pe.take_control
    cs.reset_player = pe.reset_player
    cs.sound_bank = pe.sound_bank
    cs.sound_slots = pe.sound_slots
    cs.lead_in = pe.lead_in
    cs.start_frame = scene.frame_start
    for name, texlist in pe.textures:
        t = cs.textures.add()
        t.name, t.texlist = name, texlist
    if pe.declarations.strip() or pe.locals:
        text = bpy.data.texts.new("%s declarations.c" % ev)
        text.from_string(pe.declarations)
        cs.declarations = text
    cs.local_declarations = " ".join(pe.locals)

    coll = None
    if make_objects:
        coll = bpy.data.collections.new(collection_name or ("SAS " + ev.upper()))
        scene.collection.children.link(coll)

    for key in pe.actor_order:
        pa = pe.actors[key]
        a = cs.actors.add()
        a.name = pa.name
        a.kind = pa.kind
        a.player_index = pa.player_index
        a.character = pa.character
        a.create_symbol = pa.create_symbol
        a.spawn_step = pa.spawn_step
        a.despawn_step = pa.despawn_step
        a.transform_export = 'NONE'
        a.shadow = 0.0
        a.ground = 'DEFAULT'
        a.custom_spawn = pa.kind == 'TASK' and not pa.spawned
        if make_objects:
            obj = bpy.data.objects.new("%s %s" % (ev, pa.name), None)
            obj.empty_display_type = 'ARROWS' if pa.kind in ('ACTOR', 'TASK') else 'SINGLE_ARROW'
            obj.empty_display_size = 6.0 * scale
            obj["sas_stand_in"] = True
            coll.objects.link(obj)
            if pa.pos is not None:
                obj.location = sa1.to_blender(pa.pos, scale)
            if pa.ang is not None:
                if pa.kind in sa1.PLAYER_KINDS:
                    obj.rotation_euler = (0.0, 0.0, sa1.blender_yaw_for_heading(pa.ang[1], '-X'))
                    a.forward_axis = '-X'
                else:
                    obj.rotation_euler = sa1.task_angles_to_actor_rotation(pa.ang).to_euler('XYZ')
            if pa.kind in sa1.PLAYER_KINDS:
                # SINGLE_ARROW points +Z: lay it along -X, the way players face
                obj.empty_display_type = 'PLAIN_AXES'
            a.object = obj

    for pc in pe.commands:
        c = cs.commands.add()
        c.step = pc.step
        c.type = pc.type
        for k, v in pc.values.items():
            if k == "vec" or k == "vec2":
                v = tuple(x * scale for x in v)
            try:
                setattr(c, k, v)
            except (AttributeError, TypeError, ValueError):
                c.note = (c.note + " %s=%r" % (k, v)).strip()
    return cs
