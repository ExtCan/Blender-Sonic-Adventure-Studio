# SPDX-License-Identifier: GPL-3.0-or-later
"""Reads the simple C of Custom C commands, so that the game can run it in Blender too.

What event scripts are made of: calls, conditions, assignments, and reads of
where a task is. A line that has more in it only runs in the exported script.
"""

import re

TOKEN = re.compile(r"""\s*(?:
    (?P<float>(?:\d+\.\d*|\.\d+)(?:[eE][-+]?\d+)?[fF]?|\d+[eE][-+]?\d+[fF]?|\d+[fF](?!\w))
  | (?P<int>0[xX][0-9a-fA-F]+|\d+)[uUlL]*
  | (?P<name>[A-Za-z_]\w*)
  | "(?P<text>(?:[^"\\]|\\.)*)"
  | (?P<op>->|\+=|-=|\|=|&=|==|!=|<=|>=|<<|>>|&&|\|\||[-+*/%&|^~!<>=()\[\]{};,.?:])
)""", re.X)
ORDER = {"||": 1, "&&": 2, "|": 3, "^": 4, "&": 5, "==": 6, "!=": 6, "<": 7, ">": 7, "<=": 7, ">=": 7,
         "<<": 8, ">>": 8, "+": 9, "-": 9, "*": 10, "/": 10, "%": 10}
#: macros that Runner does itself
KNOWN = {"MOTION_OF", "EVENT_KILL"}
CASTS = {"int", "Sint32", "Uint32", "Sint16", "Uint16", "Sint8", "Uint8", "Float", "float", "Angle", "Bool"}

#: what SAS knows of the game's structures: type -> {field: (offset, type)}
STRUCTS = {
    "task": {"work": (32, "task_work*")},
    "task_work": {"vars": (8, "?"), "ang": (0x14, "angles"), "pos": (0x20, "vector"), "scl": (0x2C, "vector")},
    "vector": {"x": (0, "f"), "y": (4, "f"), "z": (8, "f")},
    "angles": {"x": (0, "i"), "y": (4, "i"), "z": (8, "i")},
    "action": {"object": (0, "I"), "motion": (4, "I")},
    "event_dust_work": {"params": (16, "dust_params*"), "timer": (20, "i"), "interval": (24, "i"), "pos": (0x20, "vector")},
    "dust_params": {"scale": (0, "f"), "growth": (4, "f"), "rate": (8, "f"), "drag": (12, "f"), "lift": (16, "f"),
                    "pos": (20, "vector"), "speed": (32, "vector"), "color": (44, "argb")},
    "argb": {"a": (0, "f"), "r": (4, "f"), "g": (8, "f"), "b": (12, "f")},
    "tails_vars": {"own": (8, "B[]")},
}


#: the game's variables that scripts read or set, and the arrays they index: (type of an element, its size)
VARIABLES = {"text_language": "i", "voice_language": "i"}
ARRAYS = {"event_flags": ("B", 1), "player_work": ("task_work*", 4), "event_sprite_texlists": ("?", 8)}


class Unread(Exception):
    """More C than SAS reads."""


def plain(code):
    """code without the original's detours: *(NJS_ACTION(*)[1])&action is the action, and *(i + table) is table[i]."""
    code = re.sub(r"\*\s*\(\s*NJS_ACTION\s*\(\s*\*\s*\)\s*\[1\]\s*\)\s*&", "&", code)
    return re.sub(r"\(\s*\*\s*\(\s*text_language\s*\+\s*(\w+)\s*\)\s*\)", r"\1[text_language]", code)


def tokens(code):
    code = re.sub(r"/\*.*?\*/|//[^\n]*", " ", code, flags=re.S)
    code = plain(code)
    out, at = [], 0
    code = code.rstrip()
    while at < len(code):
        m = TOKEN.match(code, at)
        if not m or m.end() == at:
            raise Unread(code[at:at + 20])
        out.append((m.lastgroup, m.group(m.lastgroup)))
        at = m.end()
    out.append(("end", ""))
    return out


class _Parser:
    def __init__(self, code):
        self.t = tokens(code)
        self.at = 0

    def peek(self, text=None):
        return self.t[self.at][1] == text and self.t[self.at][0] in ("op", "name") if text else self.t[self.at]

    def take(self, text=None):
        kind, value = self.t[self.at]
        if text is not None and (value != text or kind not in ("op", "name")):
            raise Unread("%r where %r should be" % (value, text))
        self.at += 1
        return kind, value

    def statements(self):
        out = []
        while self.peek()[0] != "end":
            out.append(self.statement())
        return out

    def statement(self):
        if self.peek(";"):
            self.take()
            return ("block", [])
        if self.peek("{"):
            self.take()
            out = []
            while not self.peek("}"):
                out.append(self.statement())
            self.take("}")
            return ("block", out)
        if self.peek("if"):
            self.take()
            self.take("(")
            test = self.expression()
            self.take(")")
            then, other = self.statement(), ("block", [])
            if self.peek("else"):
                self.take()
                other = self.statement()
            return ("if", test, then, other)
        if self.peek()[1] in ("for", "while", "do", "switch", "return", "goto", "static", "struct"):
            raise Unread(self.peek()[1])
        if self.peek()[0] == "name" and self.t[self.at + 1] == ("op", ":"):
            self.at += 2  # a label
            return ("block", [])
        inner = self.assignment()
        self.take(";")
        return ("run", inner)

    def assignment(self):
        left = self.expression()
        for op in ("=", "+=", "-=", "|=", "&="):
            if self.peek(op):
                self.take()
                right = self.assignment()
                return ("set", left, right if op == "=" else ("two", op[0], left, right))
        return left

    def expression(self, least=1):
        left = self.unary()
        while True:
            kind, op = self.peek()
            if kind == "op" and op == "?" and least == 1:
                self.take()
                a = self.expression()
                self.take(":")
                return ("pick", left, a, self.expression())
            if kind != "op" or ORDER.get(op, 0) < least:
                return left
            self.take()
            left = ("two", op, left, self.expression(ORDER[op] + 1))

    def unary(self):
        kind, value = self.peek()
        if kind == "op" and value in "-!~&*+":
            self.take()
            return ("one", value, self.unary())
        if kind == "op" and value == "(" and self.t[self.at + 1][1] in CASTS | {"void", "struct", "const"}:
            start = self.at
            self.take()
            words = []
            while not self.peek(")"):
                words.append(self.take()[1])
            self.take()
            if any(w not in CASTS | {"void", "struct", "const", "*"} and self.t[start + 2][1] != w for w in words):
                raise Unread(" ".join(words))
            return ("cast", words, self.unary())
        return self.postfix(self.primary())

    def primary(self):
        kind, value = self.take()
        if kind == "int":
            return ("number", int(value, 16 if value[:2].lower() == "0x" else 8 if value[0] == "0" and len(value) > 1 else 10))
        if kind == "float":
            return ("number", float(value.rstrip("fF")))
        if kind == "text":
            return ("text", value)
        if kind == "name":
            return ("name", value)
        if value == "(":
            inner = self.assignment()
            while self.peek(","):
                self.take()
                inner = ("then", inner, self.assignment())
            self.take(")")
            return inner
        raise Unread(value)

    def postfix(self, left):
        while True:
            if self.peek("("):
                self.take()
                args = []
                while not self.peek(")"):
                    args.append(self.assignment())
                    if not self.peek(")"):
                        self.take(",")
                self.take()
                left = ("call", left, args)
            elif self.peek("->") or self.peek("."):
                op = self.take()[1]
                left = ("field", op, left, self.take()[1])
            elif self.peek("["):
                self.take()
                left = ("item", left, self.expression())
                self.take("]")
            else:
                return left


def parse(code):
    return _Parser(code).statements()


def constant(text, value_of):
    """The number an expression of constants comes to. value_of gives a name's, or None."""
    p = _Parser(text)
    tree = p.expression()
    if p.peek()[0] != "end":
        raise Unread(text)
    run = Runner(None, None, lambda _name: 0, None)
    run._name = lambda name: _constant(name, value_of)
    steps = run.value(tree)
    try:
        next(steps)
    except StopIteration as done:
        if isinstance(done.value[0], (int, float)):
            return done.value[0]
    raise Unread(text)


def _constant(name, value_of):
    v = value_of(name)
    if v is None:
        raise Unread(name)
    return v, "f" if isinstance(v, float) else "i"


def expand(code, macros, depth=0):
    """code with macros ({name: (parameters or None, body)}) written out."""
    if not macros or depth > 8:
        return code
    out, at = [], 0
    for m in re.finditer(r'"(?:[^"\\]|\\.)*"|\b[A-Za-z_]\w*\b', code):
        if m.start() < at or m.group() not in macros:
            continue
        params, body = macros[m.group()]
        end = m.end()
        if params is not None:
            args, end = _arguments(code, end)
            if args is None or len(args) != len(params):
                continue
            swap = dict(zip(params, args))
            body = re.sub(r"\b[A-Za-z_]\w*\b", lambda w: swap.get(w.group(), w.group()), body)
        out += [code[at:m.start()], body]
        at = end
    if not out:
        return code
    return expand("".join(out) + code[at:], macros, depth + 1)


def _arguments(code, at):
    while at < len(code) and code[at].isspace():
        at += 1
    if at >= len(code) or code[at] != "(":
        return None, at
    args, depth, start = [], 0, at + 1
    for i in range(at, len(code)):
        c = code[i]
        depth += (c == "(") - (c == ")")
        if depth == 0 or depth == 1 and c == ",":
            args.append(code[start:i].strip())
            start = i + 1
            if depth == 0:
                return args if args != [""] else [], i + 1
    return None, at


class Runner:
    """Runs parsed lines. names gives the constants, address the place of a C name, add_text that of a string."""

    def __init__(self, session, names, address, add_text):
        self.s, self.names, self.address, self.add_text = session, names, address, add_text
        self.locals = {}

    def run(self, statements):
        """A generator of the calls the lines make, as EventSession.begin takes them."""
        for st in statements:
            yield from self._statement(st)

    def lacks(self, tree):
        """The first name in parsed lines that SAS can't place, or None: lines run whole or not at all."""
        if isinstance(tree, list):
            return next((n for n in map(self.lacks, tree) if n), None)
        kind = tree[0]
        if kind == "name":
            n = tree[1]
            return None if n in self.locals or n in self.s.slots or n in self.names or self.address(n) else n
        if kind == "set" and tree[1][0] == "name" and tree[1][1] not in self.s.slots:
            return self.lacks(tree[2])
        if kind == "call" and tree[1][0] == "name" and tree[1][1] in KNOWN | {"event_get_player"}:
            return self.lacks(tree[2])
        if kind == "cast":
            return self.lacks(tree[2])
        if kind == "field":
            return self.lacks(tree[2])
        parts = [t for t in tree[1:] if isinstance(t, (tuple, list))]
        return next((n for n in map(self.lacks, parts) if n), None)

    def _statement(self, st):
        kind = st[0]
        if kind == "block":
            yield from self.run(st[1])
        elif kind == "if":
            test = (yield from self.value(st[1]))[0]
            yield from self._statement(st[2] if test else st[3])
        else:
            yield from self.value(st[1])

    def _assign(self, target, right):
        value, of = yield from self.value(right)
        if target[0] == "name" and target[1] not in self.s.slots and target[1] not in VARIABLES:
            if target[1] not in self.locals and self.address(target[1]):
                raise Unread("%s = " % target[1])  # one of the game's variables, of a size SAS doesn't know
            self.locals[target[1]] = value, of
        elif target[0] == "name" and target[1] in self.s.slots:
            self.s.put("I", self.s.slots[target[1]], int(value) & 0xFFFFFFFF)
        else:
            at, to = yield from self.place(target)
            if to not in ("f", "i", "I", "B"):
                raise Unread("an assignment to a %s" % to)
            self.s.put(to, at, float(value) if to == "f" else int(value) & 0xFF if to == "B" else int(value))
        return value, of

    def place(self, e):
        """(address, type) of something in memory."""
        if e[0] == "field":
            _f, op, left, name = e
            if op == "->":
                at, of = yield from self.value(left)
                if not of.endswith("*"):
                    raise Unread("->%s" % name)
                of = of[:-1]
            else:
                at, of = yield from self.place(left)
            field = STRUCTS.get(of, {}).get(name)
            if field is None:
                raise Unread("%s of a %s" % (name, of or "?"))
            if not at:
                raise Unread("%s of a task that isn't there" % name)
            return at + field[0], field[1]
        if e[0] == "one" and e[1] == "*":
            at, of = yield from self.value(e[2])
            return at, of[:-1]
        if e[0] == "item":
            index = (yield from self.value(e[2]))[0]
            if e[1][0] == "name" and e[1][1] in ARRAYS:
                of, size = ARRAYS[e[1][1]]
                at = self.address(e[1][1])
                if not at:
                    raise Unread(e[1][1])
                return at + size * int(index), of
            if e[1][0] == "field":
                at, of = yield from self.place(e[1])
                if of != "B[]":
                    raise Unread("an array's element")
                return at + int(index), "B"
            at, of = yield from self.value(e[1])
            if not of.startswith("text"):
                raise Unread("an array's element")
            return at + 4 * int(index), of[:-1]
        if e[0] == "name":
            at = self.address(e[1])
            if not at:
                raise Unread(e[1])
            if e[1] in VARIABLES:
                return at, VARIABLES[e[1]]
            return at, "action" if e[1].endswith("_action") or "_action_" in e[1] else "?"
        raise Unread("a place")

    def value(self, e):
        """(value, type) of an expression."""
        kind = e[0]
        if kind == "number":
            return e[1], "f" if isinstance(e[1], float) else "i"
        if kind == "text":
            return self.add_text(e[1]), "?*"
        if kind == "name":
            return self._name(e[1])
        if kind == "cast":
            v, of = yield from self.value(e[2])
            if "*" in e[1]:
                return v, next((w for w in e[1] if w in STRUCTS), "?") + "*" * e[1].count("*")
            return (float(v), "f") if e[1][-1].lower() == "float" else (int(v), "i")
        if kind == "one":
            if e[1] == "&":
                at, of = yield from self.place(e[2])
                return at, of + "*"
            if e[1] == "*":
                return self._read(*(yield from self.place(e)))
            v, of = yield from self.value(e[2])
            return {"-": lambda: -v, "+": lambda: v, "!": lambda: int(not v), "~": lambda: ~int(v)}[e[1]](), of
        if kind == "pick":
            test = (yield from self.value(e[1]))[0]
            return (yield from self.value(e[2] if test else e[3]))
        if kind == "two":
            return (yield from self._two(*e[1:]))
        if kind == "set":
            return (yield from self._assign(e[1], e[2]))
        if kind == "then":
            yield from self.value(e[1])
            return (yield from self.value(e[2]))
        if kind in ("field", "item"):
            return self._read(*(yield from self.place(e)))
        if kind == "call":
            return (yield from self._call(e[1], e[2]))
        raise Unread(kind)

    def _read(self, at, of):
        if of in ("f", "i", "I", "B"):
            return self.s.get(of, at), "f" if of == "f" else "i"
        if of.endswith("*"):
            return self.s.get("I", at), of
        if of == "text":
            return self.s.get("I", at), "?*"
        raise Unread("a whole %s" % of)

    def _name(self, name):
        if name in self.locals:
            return self.locals[name]
        if name in self.s.slots:
            return self.s.slot_task(name), "task*"
        if name in self.names:
            v = self.names[name]
            return v, "f" if isinstance(v, float) else "i"
        at = self.address(name)
        if not at:
            raise Unread(name)
        if name in VARIABLES:
            return self.s.get(VARIABLES[name], at), VARIABLES[name]
        if name.endswith("_messages"):
            return at, "text**" if re.fullmatch(r"ev\w{4}_messages", name) else "text*"
        return at, "?*"  # an array, a text or a function: its address is its value

    def _two(self, op, left, right):
        a, of = yield from self.value(left)
        if op == "&&" and not a or op == "||" and a:
            return int(bool(a)), "i"
        b, other = yield from self.value(right)
        if op in ("&&", "||"):
            return int(bool(b)), "i"
        if op in ("==", "!=", "<", ">", "<=", ">="):
            return int({"==": a == b, "!=": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]), "i"
        result = "f" if "f" in (of, other) else "i"
        if of.startswith("text") and op == "+" or other.startswith("text") and op == "+":
            # what a pointer to pointers points at
            return (a + 4 * int(b), of) if of.startswith("text") else (4 * int(a) + b, other)
        if op in "+-*":
            v = a + b if op == "+" else a - b if op == "-" else a * b
        elif op in "/%":
            if not b:
                raise Unread("a division by zero")
            if result == "f":
                v = a / b
            else:
                v = abs(a) // abs(b) * (1 if (a < 0) == (b < 0) else -1)
                v = v if op == "/" else a - b * v
        else:
            a, b = int(a), int(b)
            v = {"|": a | b, "&": a & b, "^": a ^ b, "<<": a << (b & 31), ">>": a >> (b & 31)}[op]
        return v, result

    def _call(self, function, args):
        if function[0] != "name":
            raise Unread("a call through a pointer")
        name = function[1]
        if name == "event_get_player" and len(args) == 1:
            return self.s.player_task(int((yield from self.value(args[0]))[0])), "task*"
        if name == "MOTION_OF" and len(args) == 1:
            at, _of = yield from self.place(args[0])
            return self.s.get("I", at + 4), "?*"
        if name == "EVENT_KILL" and len(args) == 1 and args[0][0] == "name" and args[0][1] in self.s.slots:
            name, args = "event_kill_task", [("slot", args[0][1])]
        at = self.address(name)
        if not at or name in self.names:
            raise Unread(name)
        values = []
        for a in args:
            if a[0] == "slot" or a[0] == "one" and a[1] == "&" and a[2][0] == "name" and a[2][1] in self.s.slots:
                values.append(self.s.slots[a[1] if a[0] == "slot" else a[2][1]])
                continue
            v, of = yield from self.value(a)
            if of == "task*" and not v:
                raise Unread("a task that isn't there")
            values.append(v if isinstance(v, float) else int(v))
        yield at, values, None
        return self.s.last_result, "task*" if name.endswith("_create") or name == "event_eggmobile_get_task" else "i"
