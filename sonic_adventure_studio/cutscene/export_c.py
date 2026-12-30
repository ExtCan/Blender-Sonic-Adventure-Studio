# SPDX-License-Identifier: GPL-3.0-or-later
"""Write a compiled cutscene as an SA1 event module in the decomp's style.

An event module is three files in events/evXXXX/:
  head.c    the module head the loader reads (entry + texture list)
  script.h  the entry and texture list declarations
  script.c  the script: messages, paths, task slots and evXXXX_script(phase)

The output follows events/ev0001/script.c: C89, 8-space bodies inside the
phase switch, 80 columns, floats as 362.5F and angles in hex.
"""

import datetime
import os
import shutil

from ..core import sa1
from . import calls

MARK = "made with Sonic Adventure Studio"
WIDTH = 80
BODY = " " * 8

# --------------------------------------------------------------------------
# Formatting
# --------------------------------------------------------------------------

def f(v):
    return sa1.c_float(v)


def xyz(p):
    return "%s, %s, %s" % (f(p[0]), f(p[1]), f(p[2]))


def split_args(text):
    out = []
    depth = 0
    quote = False
    cur = []
    i = 0
    while i < len(text):
        ch = text[i]
        if quote:
            cur.append(ch)
            if ch == "\\" and i + 1 < len(text):
                cur.append(text[i + 1])
                i += 1
            elif ch == '"':
                quote = False
        elif ch == '"':
            quote = True
            cur.append(ch)
        elif ch in "([{":
            depth += 1
            cur.append(ch)
        elif ch in ")]}":
            depth -= 1
            cur.append(ch)
        elif ch == "," and depth == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    if cur or out:
        out.append("".join(cur).strip())
    return out


def wrap_call(indent, text, width=WIDTH):
    """Break a call over lines at its commas, aligned after the paren, the
    way clang-format lays out the decomp."""
    line = indent + text
    if len(line) <= width or "(" not in text or not text.endswith(");"):
        return [line]
    p = text.index("(")
    head = indent + text[:p + 1]
    args = split_args(text[p + 1:-2])
    if len(head) > width // 2:
        lines = [head]
        pad = indent + "    "
    else:
        lines = []
        pad = " " * len(head)
    cur = pad if lines else head
    filled = False
    for i, a in enumerate(args):
        piece = a + (", " if i < len(args) - 1 else ");")
        if filled and len(cur) + len(piece.rstrip()) > width:
            lines.append(cur.rstrip())
            cur = pad
            filled = False
        cur += piece
        filled = True
    lines.append(cur.rstrip())
    return lines


def comment_lines(indent, text, width=WIDTH):
    words = text.replace("*/", "* /").split()
    if not words:
        return []
    lines = []
    cur = indent + "/* "
    for w in words:
        if len(cur) + len(w) + 1 > width - 3 and cur.strip() not in ("/*", "*"):
            lines.append(cur.rstrip())
            cur = indent + " * "
        cur += w + " "
    if len(cur) + 2 > width:
        lines.append(cur.rstrip())
        lines.append(indent + " */")
    else:
        lines.append(cur + "*/")
    return lines


# --------------------------------------------------------------------------
# Ops
# --------------------------------------------------------------------------

#: a mouth goes on from the nearer of the two shapes it is between. Live playing does the same (live.Script.face)
FACE_FUNCTION = """static void NAME(struct task *task, struct event_mouth_key *keys, int at_once)
{
    struct task_work *work;
    struct event_mouth *mouth;

    if (task == NULL) {
        return;
    }
    work = task->work;
    mouth = &work->event->mouth;
    if (mouth->steps == 0) {
        mouth->shape = 0;
        mouth->next_shape = 0;
    } else if (mouth->timer * 2 < mouth->steps) {
        mouth->next_shape = mouth->shape;
    }
    if (at_once) {
        mouth->next_shape = keys->shape;
    }
    mouth->timer = 0;
    mouth->steps = 1;
    mouth->text = NULL;
    mouth->script = keys;
}
"""


class Writer:
    def __init__(self, compiled):
        self.c = compiled
        self.ev = compiled.event
        self.fade = "%s_fade" % self.ev
        self.text_macro = "%s_TEXT" % self.ev.upper()

    def call(self, text):
        return wrap_call(BODY, text)

    def lines(self, made):
        """C lines of a list of calls."""
        out = []
        for c in made:
            if isinstance(c, calls.Call):
                text = c.c()
                out += [BODY + line for line in text.split("\n")] if "\n" in text else self.call(text)
            elif c.comment:
                out += comment_lines(BODY, c.lines[0])
            else:
                out += [BODY + line.rstrip() if line.strip() else "" for line in c.lines]
        return out

    # ------------------------------------------------------------- sections

    def header(self):
        c = self.c
        apart = calls.texts_apart(c)
        out = []
        title = "%s: %s" % (self.ev.upper(), c.description or c.cs_name)
        out += comment_lines("", "%s. %s, %s" % (title.rstrip("."), MARK, datetime.date.today().isoformat()))
        out += [
            "#include <ninja.h>",
            "#include <sg_xpt.h>",
            *(("#include <string.h>",) if apart else ()),
            "",
            '#include "%s/script.h"' % self.ev,
            '#include "event/event.h"',
            '#include "event/play.h"',
            *(('#include "player/player.h"',) if "super" in c.uses else ()),
            '#include "shared/fade.h"',
            '#include "shared/move.h"',
            '#include "shared/sound.h"',
            '#include "sound/sound.h"',
            '#include "sound/stream.h"',
            *(('#include "system/bitmap.h"',) if apart else ()),
            "#if REGION > REGION_JAPAN",
            '#include "system/language.h"',
            "#endif",
            '#include "system/task.h"',
            '#include "system/texture.h"',
            *(('#include "system/thread.h"',) if apart else ()),
            "",
        ]
        return out

    def externs(self):
        c = self.c
        out = []
        by_type = {}
        for sym, ctype in sorted(c.externs.items()):
            by_type.setdefault(ctype, []).append(sym)
        for ctype in ("NJS_OBJECT", "NJS_MOTION", "NJS_ACTION", "NJS_TEXLIST"):
            for sym in by_type.get(ctype, ()):
                out.append("extern %s %s;" % (ctype, sym))
        for sym, proto in sorted(c.functions.items()):
            out.append(proto)
        if out:
            out.append("")
        return out

    def paths(self):
        out = []
        for sym, pts in self.c.paths.items():
            points = sym[:-len("_path")] + "_points" if sym.endswith("_path") else sym + "_points"
            out.append("static struct event_path_point %s[%d] = {" % (points, len(pts)))
            for ax, ay, az, p in pts:
                out.append("    {%d, %d, %d, {%s}}," % (ax, ay, az, xyz(p)))
            out.append("};")
            out.append("")
            out += wrap_call("", "static struct event_path %s = {%d, %s};" % (sym, len(pts), points))
            out.append("")
        return out

    def faces(self):
        """The faces as mouth scripts, and what has a mouth follow one."""
        if "face" not in self.c.uses:
            return []
        out = []
        for sym, keys in self.c.faces.items():
            rows = ["{%d, %d}" % k for k in keys] + ["{0, 0}"]
            out.append("static struct event_mouth_key %s[] = {" % sym)
            out += ["    %s," % ", ".join(rows[i:i + 6]) for i in range(0, len(rows), 6)]
            out += ["};", ""]
        out += comment_lines("", "have a mouth ease into a face and hold it, or with no keys let go of the script it is in. at_once "
                                 "is for a face that is on from the start")
        out += FACE_FUNCTION.replace("NAME", calls.face_function(self.ev)).split("\n")
        return out

    def motions(self):
        out = []
        for m in self.c.motions.values():
            out += m.c(f)
            out.append("")
        return out

    def messages(self):
        msgs = self.c.messages
        if not msgs:
            return []
        ev = self.ev
        n = len(msgs)
        out = ["/* the event's messages in each language of text_language */"]

        def table(lang_index):
            lang = sa1.TEXT_LANGUAGES[lang_index]
            enc = sa1.TEXT_ENCODINGS[lang_index]
            lines = ["static const char *%s_%s_messages[%d] = {" % (ev, lang, n)]
            for m in msgs:
                text = m[lang_index] or m[1] or next((t for t in m if t), "")
                lines.append("    %s," % sa1.c_string(text, enc))
            lines.append("};")
            return lines

        out += table(0)
        out.append("#if REGION > REGION_JAPAN")
        for i in range(1, len(sa1.TEXT_LANGUAGES)):
            out += table(i)
        out.append("static const char **%s_messages[TEXT_LANGUAGES] = {" % ev)
        out.append("    " + ", ".join("%s_%s_messages" % (ev, l) for l in sa1.TEXT_LANGUAGES[:3]) + ",")
        out.append("    " + ", ".join("%s_%s_messages" % (ev, l) for l in sa1.TEXT_LANGUAGES[3:]) + "};")
        out.append("#define %s(n) (%s_messages[text_language][(n)])" % (self.text_macro, ev))
        out.append("#else")
        out.append("#define %s(n) (%s_japanese_messages[(n)])" % (self.text_macro, ev))
        out.append("#endif")
        out.append("")
        return out

    def slots(self):
        out = []
        seen = set()
        names = list(self.c.slots)
        if "fade" in self.c.uses:
            names.append(self.fade)
        for s in names:
            if s not in seen:
                seen.add(s)
                out.append("static struct task *%s = NULL;" % s)
        if out:
            out.append("")
        return out

    def text_thread(self):
        """The messages, on a thread of their own: a message holds the thread that shows it while it fades."""
        name = self.ev + "_text"
        body = []
        for c in calls.texts(self.c, self.fade, self.text_macro):
            body += wrap_call("    ", c.c())
        return [
            "/* the data of the messages' thread, laid out as an event thread's */",
            "struct %s_data {" % name,
            "    struct event *event;",
            "    struct bitmap window;",
            "};",
            "",
            "static struct thread *%s = NULL;" % name,
            "",
            "static void %s_destroy(void)" % name,
            "{",
            "    struct %s_data *data = thread_get_data(NULL);" % name,
            "",
            "    bitmap_release(&data->window);",
            "}",
            "",
            "/* show the messages. each fade holds the thread it runs on, and the script has",
            " * to go on meanwhile */",
            "static void %s_run(void)" % name,
            "{",
            "    struct %s_data *data = thread_get_data(NULL);" % name,
            "",
            "    memset(data, 0, sizeof(*data));",
            "    thread_set_destructor(NULL, %s_destroy);" % name,
            *body,
            "    /* the script's end destroys it */",
            "    for (;;) {",
            "        event_wait(1);",
            "    }",
            "}",
            "",
        ]

    def script(self):
        c = self.c
        ev = self.ev
        play, end = calls.play(c, self.fade, self.text_macro), calls.end(c, self.fade)
        out = self.text_thread() if "text_thread" in c.uses else []
        out += ["void %s_script(int phase)" % ev, "{"]
        if c.locals:
            out += ["    " + d for d in c.locals]
            out.append("")
        out += ["    switch (phase) {", "    case EVENT_LOAD:", BODY + "break;", "    case EVENT_PLAY:"]
        out += self.lines(play)
        out.append(BODY + "break;")
        out.append("    case EVENT_END:")
        out += self.lines(end)
        out += [BODY + "break;", "    case EVENT_UNLOAD:", BODY + "break;", "    }", "}", ""]
        return out

    def textures(self):
        ev = self.ev
        out = ["struct texture_pvm %s_textures[] = {" % ev]
        for name, texlist in self.c.textures:
            if texlist:
                out.append("    {%s, &%s}," % (sa1.c_string(name), texlist))
        out.append("    {NULL, NULL},")
        out.append("};")
        return out

    def script_c(self):
        out = self.header()
        tex_externs = [t for _n, t in self.c.textures if t and t not in self.c.externs]
        for t in tex_externs:
            self.c.externs[t] = "NJS_TEXLIST"
        out += self.externs()
        if self.c.declarations.strip():
            out.append("/* declarations kept from the original script */")
            out += self.c.declarations.rstrip("\n").split("\n")
            out.append("")
        out += self.motions()
        out += self.paths()
        out += self.faces()
        out += self.messages()
        out += self.slots()
        out += self.script()
        out += self.textures()
        return "\n".join(out) + "\n"

    def script_h(self):
        ev = self.ev
        guard = "%s_SCRIPT_H" % ev.upper()
        lines = comment_lines("", "%s.PRS, %s. %s" % (ev.upper(), self.c.description or self.c.cs_name, MARK))
        lines += [
            "#ifndef %s" % guard,
            "#define %s" % guard,
            "",
            '#include "system/texture.h"',
            "",
            "extern struct texture_pvm %s_textures[];" % ev,
            "",
            "void %s_script(int phase);" % ev,
            "",
            "#endif",
        ]
        return "\n".join(lines) + "\n"

    def head_c(self):
        ev = self.ev
        return "\n".join([
            '#define EVENT_INCLUDE "%s/script.h"' % ev,
            "#define EVENT_HEAD %s_head" % ev,
            "#define EVENT_ENTRY %s_script" % ev,
            "#define EVENT_TEXTURES %s_textures" % ev,
            '#include "shared/head.h"',
        ]) + "\n"


def script_text(compiled):
    return Writer(compiled).script_c()


def write_event(compiled, events_dir, backup=True):
    """Write head.c, script.h and script.c into events_dir/evXXXX.
    A script.c that SAS didn't write is kept as script.c.sas-backup.
    Returns the list of files written."""
    w = Writer(compiled)
    folder = os.path.join(events_dir, compiled.event)
    os.makedirs(folder, exist_ok=True)
    files = {
        "script.c": w.script_c(),
        "script.h": w.script_h(),
        "head.c": w.head_c(),
    }
    written = []
    for name, text in files.items():
        path = os.path.join(folder, name)
        if os.path.exists(path) and backup:
            with open(path, encoding="utf-8", errors="replace") as fh:
                old = fh.read()
            bak = path + ".sas-backup"
            if MARK not in old and not os.path.exists(bak):
                shutil.copy2(path, bak)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        written.append(path)
    return written
