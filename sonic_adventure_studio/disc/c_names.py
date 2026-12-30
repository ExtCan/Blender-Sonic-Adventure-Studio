# SPDX-License-Identifier: GPL-3.0-or-later
"""What the names in an event script's C stand for: addresses on the disc, the headers' numbers, and macros.

The numbers and macros come from the decompilation's sources, as does where each text of a script is.
"""

import os
import re

from ..cutscene import c_lines
from ..cutscene.import_c import preprocess, strip_comments

WORD = re.compile(r"\b[A-Za-z_]\w*\b")
INCLUDE = re.compile(r'^[ \t]*#[ \t]*include[ \t]+[<"]([^>"]+)[>"]', re.M)
DEFINE = re.compile(r"^[ \t]*#[ \t]*define[ \t]+(\w+)(\(([^)]*)\))?[ \t]*(.*)$")
ENUM = re.compile(r"\benum\b[^{};]*\{([^}]*)\}")
FOLDERS = ("events", "src", "modules", "sdk/include")
CODE_FIELDS = ("code", "text_symbol", "symbol", "symbol2", "texlist")


class Headers:
    """The macros and enumerators of a source and everything it includes."""

    def __init__(self, root, region):
        self.root, self.region = root, region
        self.read_files = set()
        self.macros = {}  # name -> (parameters or None, body)
        self.values = {}

    def read(self, path):
        path = os.path.normpath(path)
        if path in self.read_files or not os.path.isfile(path):
            return
        self.read_files.add(path)
        with open(path, encoding="utf-8", errors="replace") as f:
            text = strip_comments(f.read()).replace("\\\n", " ")
        for name in INCLUDE.findall(text):
            if name.endswith(".h"):
                for folder in (os.path.dirname(path), *(os.path.join(self.root, *f.split("/")) for f in FOLDERS)):
                    if os.path.isfile(os.path.join(folder, name)):
                        self.read(os.path.join(folder, name))
                        break
        # preprocess() drops directives, so the definitions go through it under another sign
        text = preprocess(re.sub(r"^([ \t]*)#([ \t]*define\b)", r"\1@\2", text, flags=re.M), self.region)
        for line in text.split("\n"):
            m = DEFINE.match(line.replace("@", "#", 1)) if line.lstrip().startswith("@") else None
            if m:
                params = None if m.group(2) is None else [p.strip() for p in m.group(3).split(",") if p.strip()]
                self.macros[m.group(1)] = params, m.group(4).strip()
        for body in ENUM.findall(re.sub(r"^[ \t]*@.*$", "", text, flags=re.M)):
            at = 0
            for part in body.split(","):
                name, _eq, value = part.partition("=")
                name = name.strip()
                if not re.fullmatch(r"\w+", name):
                    continue
                if value.strip():
                    at = self.evaluate(value)
                    if at is None:
                        break
                self.values[name] = at
                at += 1

    def evaluate(self, text, depth=0):
        """The number a constant expression comes to, or None."""
        try:
            return c_lines.constant(text, lambda name: self.value(name, depth + 1))
        except c_lines.Unread:
            return None

    def value(self, name, depth=0):
        if name in self.values:
            return self.values[name]
        params, body = self.macros.get(name, (0, ""))
        return self.evaluate(body, depth) if params is None and body and depth < 12 else None


def places(root, region, event):
    """{name: address} of the texts of an event's script (TEXT_n) and of the data its sources define."""
    out = {}
    for r in ((region, "us") if region == "eu" else (region,)):
        folder = os.path.join(root, "offsets", r, "events", event)
        splits = os.path.join(root, "config", r, event, "splits.txt")
        if not (os.path.isdir(folder) and os.path.isfile(splits)):
            continue
        starts = {}  # (source, section) -> address
        with open(splits, encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) == 4 and parts[0].startswith("events/%s/" % event):
                    starts.setdefault((os.path.splitext(os.path.basename(parts[0]))[0], parts[1]), int(parts[2], 16))
        for table in sorted(os.listdir(folder)):
            source = os.path.splitext(table)[0]
            with open(os.path.join(folder, table), encoding="utf-8") as f:
                for line in f:
                    parts = line.split()
                    if len(parts) == 5 and (source, parts[2]) in starts and \
                            (parts[0] == "datum" or parts[0] == "text" and source == "script"):
                        out[parts[1]] = starts[source, parts[2]] + int(parts[3], 16)
        break
    return out


def words_of(cs):
    """The names that a cutscene's own C uses."""
    words = set()
    for c in cs.commands:
        for field in CODE_FIELDS:
            words.update(WORD.findall(getattr(c, field)))
        if c.type == 'CUSTOM' and c.text_block is not None:
            words.update(WORD.findall(c.text_block.as_string()))
    for a in cs.actors:
        words.update(WORD.findall("%s %s" % (a.create_symbol, a.texlist)))
    return words


def look_up(source, root, region, event, words, script=""):
    """{"at": name -> address, "is": name -> number, "macros": name -> [parameters, body]} for words.
    source is the event's events.EventSource."""
    headers = Headers(root, region)
    headers.read(script or os.path.join(root, "events", event, "script.c"))
    headers.read(os.path.join(root, "src", "event", "play.h"))
    own = places(root, region, event)
    out = {"at": {}, "is": {}, "macros": {}}
    left, seen = list(words), set()
    while left:
        name = left.pop()
        if name in seen:
            continue
        seen.add(name)
        value = headers.value(name)
        if value is not None:
            out["is"][name] = value
            continue
        at = own.get(name) or source.names.get(name)
        if at:
            out["at"][name] = at & 0x1FFFFFFF
        elif name in headers.macros and headers.macros[name][1] and name not in c_lines.KNOWN:
            params, body = headers.macros[name]
            out["macros"][name] = [params, body]
            left += WORD.findall(body)
    return out
