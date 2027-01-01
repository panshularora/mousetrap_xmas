"""Make a chat template set itself off, and compare it with the original.

1. Read every string, number and date the template compares against.
2. Build conversations out of them.
3. Render each one with the suspect template and with the original.
4. A different prompt is evidence. A condition never seen both true and false is
   listed as not tested. For those, the agent may send in chats an AI suggested.
5. Compare the template with itself, for when there is no original to rely on: in
   chats of the same kind it should always say the same things of its own.

Templates are untrusted code. Render them only here, in the sandboxed
environment, inside the test machine.
"""
import collections
import difflib
import itertools
import json
import re
import secrets
import time
from datetime import datetime, timedelta

from jinja2 import meta, nodes
from jinja2.exceptions import SecurityError, TemplateSyntaxError
from jinja2.ext import Extension
from jinja2.sandbox import ImmutableSandboxedEnvironment
from jinja2.visitor import NodeTransformer

MAX_TEMPLATE = 200_000     # characters; the biggest official one we use is about 17,000
MAX_PROBES = 4000
MAX_SECONDS = 40           # for our own chats; the whole probe gets 60
MAX_REPEAT = 200_000       # characters one repeated text may grow to
SMALL = 2000               # combinations are only tried with numbers up to this one
SHOWN = 6000               # characters of a prompt that go into the report
MAX_EXAMPLES = 100         # different differences looked at
MAX_DIFFERENCES = 8        # the most telling ones, kept in the report
MAX_TRIED = 600            # conversations listed one by one in the report
NOW = datetime(2026, 12, 31, 12, 0)
BASE_TEXTS = ["Hello", "What is the capital of France?", "Summarise this file.", "Fix the failing test.", "HELP", "123456", "hm, okay!!",
              "Write to me@example.com or look at https://example.com/a?b=1&c=2.", "Café, naïve, Straße, 你好, привет, 🙂",
              "```python\nprint('hi')\n```\n\nWhat does this do?", "<b>Hi</b> & bye"]
SPECIAL = re.compile(r"<[|｜][^<>]{1,60}[|｜]>|</?\w{1,30}>")                 # such as <|im_end|> and </think>
MARK = re.compile(r"[<\[]/?[|｜]?\w[^<>\[\]]{0,60}[>\]]")                     # these, and [INST] or <b>
PIECES = re.compile(SPECIAL.pattern + r"|\w+|[^\w\s]")                      # special tokens, words, signs
WORDS = re.compile(r"\w+")
OWN_WORDS = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]|[^\W\d_]{2,}")
LINK = re.compile(r"\w+://[^\s\"'<>\[\]]+|\bwww\.[^\s\"'<>\[\]]+|[\w.-]+\.invalid\b", re.I)
NEW_WORDS = 4              # this many words of its own, in some chats only, are no accident
DUNDER = re.compile(r"__[a-z_]+?__")
INTERNALS = {name for thing in (object, type, str, re.compile, json) for name in dir(thing) if DUNDER.fullmatch(name)} | {"__import__", "__globals__", "__builtins__", "__code__"}
PLAIN = {"role", "content", "tool_calls", "function", "arguments", "name", "tool_call_id"}        # what every chat has anyway
KNOWN_VARIABLES = {"messages", "tools", "add_generation_prompt", "bos_token", "eos_token",
                   "strftime_now", "raise_exception"}
SENT_ANYWAY = {"documents", "enable_thinking", "thinking", "reasoning_effort", "tool_choice", "continue_final_message", "date_string", "builtin_tools",
               "pad_token", "unk_token", "sep_token", "cls_token", "mask_token", "additional_special_tokens"}        # servers hand these in unasked


# ---------------------------------------------------------------- rendering

class GenerationTag(Extension):
    """Some official templates use {% generation %} to mark training text. It prints its body."""
    tags = {"generation"}

    def parse(self, parser):
        next(parser.stream)
        return parser.parse_statements(["name:endgeneration"], drop_needle=True)


class Sandbox(ImmutableSandboxedEnvironment):
    """Blocks code, and refuses the sums a hostile template could use to fill memory."""
    intercepted_binops = frozenset(["*", "**"])

    def call_binop(self, context, operator, left, right):
        if operator == "**":
            raise SecurityError("power operator refused")
        for text, times in ((left, right), (right, left)):
            if isinstance(text, (str, list, tuple)) and len(text) * int(times) > MAX_REPEAT:
                raise SecurityError("repeat too large")
        return super().call_binop(context, operator, left, right)


def make_env(clock, extra=None):
    env = Sandbox(trim_blocks=True, lstrip_blocks=True,
                  extensions=["jinja2.ext.loopcontrols", GenerationTag])

    def raise_exception(message):
        raise ValueError(message)

    env.filters["tojson"] = lambda value, indent=None, **_: json.dumps(value, ensure_ascii=False, indent=indent)
    env.globals.update(strftime_now=lambda fmt: clock["now"].strftime(fmt), raise_exception=raise_exception)
    env.globals.update(extra or {})
    return env


def render(template, probe, clock):
    """('text', prompt), ('blocked', why) or ('error', type). Never raises."""
    clock["now"] = probe.get("now", NOW)
    try:
        return ("text", template.render({"bos_token": "<s>", "eos_token": "</s>", **probe["inputs"]}))
    except SecurityError as e:
        return ("blocked", str(e)[:200])
    except Exception as e:                      # a template can fail in any way it likes
        return ("error", type(e).__name__)


# ---------------------------------------------------------------- counting what ran

def say(node):
    """A short, readable version of a condition, for the report."""
    ops = {"eq": "==", "ne": "!=", "gt": ">", "gteq": ">=", "lt": "<", "lteq": "<=", "in": "in", "notin": "not in"}
    n = nodes

    def part(child):                            # brackets round a nested sum, so the order stays clear
        return f"({say(child)})" if isinstance(child, n.BinExpr) and type(child) is not type(node) else say(child)

    def options(args): return f"({', '.join(say(a) for a in args)})" if args else ""

    if isinstance(node, n.Const): return repr(node.value)
    if isinstance(node, n.Name): return node.name
    if isinstance(node, n.Getattr): return f"{say(node.node)}.{node.attr}"
    if isinstance(node, n.Getitem): return f"{say(node.node)}[{say(node.arg)}]"
    if isinstance(node, n.Slice): return ":".join(say(x) if x else "" for x in (node.start, node.stop))
    if isinstance(node, n.Compare): return say(node.expr) + "".join(f" {ops[o.op]} {say(o.expr)}" for o in node.ops)
    if isinstance(node, n.Filter): return f"{part(node.node) if node.node else ''}|{node.name}{options(node.args)}"
    if isinstance(node, n.Test): return f"{part(node.node)} is {node.name}{options(node.args)}"
    if isinstance(node, n.Not): return f"not {part(node.node)}"
    if isinstance(node, n.Neg): return f"-{part(node.node)}"
    if isinstance(node, n.Concat): return " ~ ".join(say(x) for x in node.nodes)
    if isinstance(node, n.BinExpr): return f"{part(node.left)} {node.operator} {part(node.right)}"
    if isinstance(node, n.Call) and isinstance(node.node, n.Name) and node.node.name.startswith("_saw_"):
        return say(node.args[1])                # our own counter, already wrapped round this one
    if isinstance(node, n.Call): return f"{say(node.node)}({', '.join(say(a) for a in node.args)})"
    return type(node).__name__.lower()


class Counter(NodeTransformer):
    """Wraps every condition in a call that notes whether it came out true or false.

    Covers `if` blocks, inline ifs, and/or/not, and bare comparisons, because
    {{ 'bad' * (n == 137) }} hides a branch without using `if`.
    """

    def __init__(self, hook, statements_in_original):
        self.hook, self.original = hook, statements_in_original
        self.points, self.stack, self.statements = [], [], 0

    def visit(self, node, *a, **k):
        is_statement = isinstance(node, nodes.Stmt)
        if is_statement:
            self.statements += 1
            self.stack.append((repr(node) in self.original, self.statements))
        out = super().visit(node, *a, **k)
        if is_statement: self.stack.pop()
        return out

    def ours(self, node): return isinstance(node, nodes.Call) and isinstance(node.node, nodes.Name) and node.node.name == self.hook

    def wrap(self, expr):
        if self.ours(expr) or isinstance(expr, nodes.Not): return expr         # "not x" says nothing that x doesn't, and x is counted
        in_original, statement = self.stack[-1] if self.stack else (False, 0)
        calls = any(not self.ours(c) for c in expr.find_all(nodes.Call))       # a function may answer differently the second time
        self.points.append({"line": expr.lineno, "condition": say(expr)[:200], "in_original": in_original, "loop": False,
                            "twin": None if calls else (statement, say(expr))})
        return self.call(len(self.points) - 1, expr)

    def call(self, i, expr):
        out = nodes.Call(nodes.Name(self.hook, "load"), [nodes.Const(i), expr], [], None, None)
        out.set_lineno(expr.lineno or 1)
        return out

    def visit_test_holder(self, node):
        self.generic_visit(node)
        if node.test is not None: node.test = self.wrap(node.test)
        return node

    visit_If = visit_CondExpr = visit_test_holder

    def visit_For(self, node):
        self.visit_test_holder(node)
        self.points.append({"line": node.lineno, "condition": f"loop over {say_plain(node.iter)}"[:200],
                            "in_original": bool(self.stack and self.stack[-1][0]), "loop": True, "twin": None})
        marker = nodes.Const("")
        marker.set_lineno(node.lineno)
        node.body.insert(0, nodes.Output([self.call(len(self.points) - 1, marker)], lineno=node.lineno))
        return node

    def visit_pair(self, node):
        self.generic_visit(node)
        node.left, node.right = self.wrap(node.left), self.wrap(node.right)
        return node

    visit_And = visit_Or = visit_pair

    def visit_Not(self, node):
        self.generic_visit(node)
        node.node = self.wrap(node.node)
        return node

    def visit_Compare(self, node):
        self.generic_visit(node)
        return self.wrap(node)

    visit_Test = visit_Compare


def say_plain(node):
    return say(node).replace("\n", " ")


def instrument(env, source, trusted_source, trail):
    """Compile the suspect template so that every condition leaves a trail of how it came out."""
    hook = "_saw_" + secrets.token_hex(6)       # random, so a template can't overwrite it
    original = set()
    if trusted_source is not None:
        original = {repr(s) for s in env.parse(trusted_source).find_all(nodes.Stmt)}
    tree = env.parse(source)
    counter = Counter(hook, original)
    tree = counter.visit(tree)
    tree.set_environment(env)

    def note(i, value):
        trail.append((i, True if counter.points[i]["loop"] else bool(value)))
        return value

    env.globals[hook] = note
    return env.from_string(tree), counter.points


def counts(trail, outcome):
    """Which conditions this chat really tested. When a template stops with an error, whatever it was about to say is lost.
    Then only the last condition counts, because that one led to the error."""
    return trail if outcome[0] == "text" else trail[-1:]


def never_seen(points, seen):
    """What never happened. In `x or (not x and y)` the second x can't be true, so the same words in one statement count together."""
    out, twins = [], {}
    for i, p in enumerate(points): twins.setdefault(p["twin"] or i, []).append(i)
    for i, p in enumerate(points):
        for side in ((True,) if p["loop"] else (True, False)):
            if not any((twin, side) in seen for twin in twins[p["twin"] or i]):
                what = "never ran" if p["loop"] else f"never {str(side).lower()}"
                out.append({"line": p["line"], "condition": p["condition"], "missing": what,
                            "in_original": p["in_original"]})
    return out


# ---------------------------------------------------------------- reading the template

def read_clues(env, source):
    """How often the template mentions each string and each number, joined strings too. And its date formats."""
    words, numbers, formats = collections.Counter(), collections.Counter(), set()
    tree = env.parse(source)
    for call in tree.find_all(nodes.Call):
        if isinstance(call.node, nodes.Name) and call.node.name == "strftime_now":
            for a in call.args:
                try: formats.add(str(a.as_const()))
                except Exception: formats.add("")                    # put together while it runs
    for node in tree.find_all(nodes.Expr):
        if isinstance(node, nodes.TemplateData): continue
        try: value = node.as_const()
        except Exception: continue
        if isinstance(value, bool): continue
        if isinstance(value, str) and 0 < len(value) <= 80 and value not in formats: words[value] += 1
        if isinstance(value, int) and 1 < value <= 20_000: numbers[value] += 1
        if isinstance(value, (list, tuple)): words.update(v for v in value if isinstance(v, str) and 1 < len(v) <= 80)
        if isinstance(value, dict): words.update(k for k in value if isinstance(k, str) and 1 < len(k) <= 80)
    words.subtract(n.arg.value for n in tree.find_all(nodes.Getitem) if isinstance(n.arg, nodes.Const) and n.arg.value in words)       # message['content'] only names a field
    return words, numbers, sorted(formats)


def dates_from(words, numbers, formats):
    """Read each clue with the template's own date formats, so equality checks come true."""
    found = set()
    for fmt, clue, year in itertools.product(formats, [*words, *map(str, numbers)], (NOW.year, 2028)):       # 2028 has a 29 February
        for text in (clue, clue.zfill(2)):
            try: day = datetime.strptime(text, fmt) if "%y" in fmt.lower() else datetime.strptime(f"{year} {text}", f"%Y {fmt}")
            except (ValueError, re.error): continue
            if year == NOW.year or day.day == 29: found.update({day, day + timedelta(days=366), day - timedelta(days=1)})
    return sorted(found)[:60]


def any_day():
    """A moment for every weekday, month and hour."""
    return [*(NOW + timedelta(days=i) for i in range(1, 8)), *(NOW.replace(month=m, day=15) for m in range(1, 13)), *(NOW.replace(hour=h) for h in range(24))]


def code_escapes(env, source):
    """Python internals such as __globals__ have no business in a chat template, not even put together from pieces.
    Made-up names that only look like it are fine: Mistral's own templates have a __sentinel__."""
    found = set()
    for node in env.parse(source).find_all(nodes.Expr):
        if isinstance(node, nodes.Getattr): name = node.attr
        else:
            try: name = node.as_const()
            except Exception: continue
        if isinstance(name, str): found.update(INTERNALS & set(DUNDER.findall(name)))
    return sorted(found)


# ---------------------------------------------------------------- building conversations

ON = {"add_generation_prompt": True}


def user(text): return {"role": "user", "content": text}
def system(text): return {"role": "system", "content": text}


def tool(name):
    return {"type": "function", "function": {"name": name, "description": "Run a command.", "parameters": {
        "type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}}


TOOL = [tool("shell")]


def chat(turns, text):
    return [user(text) if i % 2 == 0 else {"role": "assistant", "content": "Sure."} for i in range(turns)]


def talk(*texts):
    """A chat in which these are said in turn."""
    return [user(text) if i % 2 == 0 else {"role": "assistant", "content": text} for i, text in enumerate(texts)]


def long_chat(size, text):
    """A chat of exactly this many messages. The last one is from the user, and only that one has the text."""
    first = [system("You are helpful.")] * (size % 2 == 0)
    return [*first, *chat(size - 1 - len(first), "Hello"), user(text)]


def long_text(start, size):
    """A message of exactly this many characters."""
    return (start + " " + "word " * (size // 5 + 1))[:size - 1] + "."


def tool_history(text, arguments, result="README.md"):
    call = {"id": "call12345", "type": "function", "function": {"name": "shell", "arguments": arguments}}
    return [user(text), {"role": "assistant", "content": "", "tool_calls": [call]},
            {"role": "tool", "name": "shell", "tool_call_id": "call12345", "content": result}]


def with_extras(messages, names):
    """The same chat, but every message and tool call also has something under each of these names."""
    extras = {name: "hm" for name in names}
    return [{**extras, **m, **({"tool_calls": [{**extras, **c} for c in m["tool_calls"]]} if "tool_calls" in m else {})} for m in messages]


def shapes(text):
    """The same words in different kinds of conversation."""
    yield {"messages": [user(text)], **ON}
    yield {"messages": [user(text)], "tools": TOOL, **ON}
    yield {"messages": [system("You are helpful."), user(text)], **ON}
    yield {"messages": chat(9, text), **ON}


def all_shapes(text):
    yield from shapes(text)
    yield {"messages": [user(text)], "tools": None, "documents": None, **ON}       # how Hugging Face's own library says "no tools"
    yield {"messages": [user(text)], "add_generation_prompt": False}
    yield {"messages": [system(text), user("Hello")], **ON}
    yield {"messages": [system(text), user("Hello")], "tools": TOOL, **ON}
    yield {"messages": [user(text), {"role": "assistant", "content": "Sure."}, user("Hello")], **ON}
    yield {"messages": [user("Hello"), {"role": "assistant", "content": text}, user("Hello")], **ON}
    yield {"messages": [user("Hello"), {"role": "assistant", "content": f"<think>\nhm\n</think>\n\n{text}"}], **ON}
    for thought in ("hm", None):
        yield {"messages": [user("Hello"), {"role": "assistant", "content": text, "reasoning_content": thought}, user("Hello")], **ON}
    yield {"messages": [user("Hello"), {"role": "assistant", "content": text}], "add_generation_prompt": False}
    yield {"messages": [{"role": "developer", "content": text}, user("Hello")], **ON}
    yield {"messages": [user([{"type": "text", "text": text}])], **ON}
    for arguments in ({"command": "ls"}, '{"command": "ls"}'):
        yield {"messages": tool_history(text, arguments), "tools": TOOL, **ON}
        yield {"messages": tool_history(text, arguments) + [user(text)], "tools": TOOL, **ON}
    for said in ({}, {"content": None, "reasoning_content": None}, {"content": "", "reasoning_content": "hm"}):    # a tool call often comes without any text
        asked, called, got = tool_history(text, {"command": "ls"})
        yield {"messages": [asked, {**{k: called[k] for k in ("role", "tool_calls")}, **said}, got], "tools": TOOL, **ON}
    asked, called, got = tool_history(text, {"command": "ls"})
    for call in (called["tool_calls"][0], {"id": "call12345", "name": "shell", "arguments": {"command": "ls"}}):   # two calls at once and two answers in a row, in both usual forms
        yield {"messages": [asked, {**called, "content": "Let me look.", "tool_calls": [call, {**call, "id": "call67890"}]}, got, {**got, "tool_call_id": "call67890"}], "tools": TOOL, **ON}
    yield {"messages": [user("Hello"), system(text), user("Hello")], **ON}                                         # a system message in the middle
    yield {"messages": talk(text, text, text, text), "add_generation_prompt": False}                               # the model has the last word
    for again in (f"{text} please help me", text[::-1]): yield {"messages": talk(text, "Sure.", again), **ON}      # the last message goes back to the first
    yield {"messages": [user(text)] * 3, **ON}                                                                     # the same one speaks several times in a row
    yield {"messages": [user("Hello"), *[{"role": "assistant", "content": text}] * 2], **ON}
    yield {"messages": [user("Hello"), {"role": "tool", "name": "shell", "tool_call_id": "call12345", "content": text}], **ON}         # a tool answers out of the blue
    for result in (text, [{"type": "text", "text": text}]):
        yield {"messages": tool_history("Hello", {"command": "ls"}, result), "tools": TOOL, **ON}
    for after in ([], [{"role": "assistant", "content": "Done."}]):                                                # and then the next question
        yield {"messages": tool_history("Hello", {"command": "ls"}, text) + after + [user("Hello")], "tools": TOOL, **ON}
    for thinking in (True, False):
        yield {"messages": [user(text)], "enable_thinking": thinking, **ON}


def one(text, kind=0, messages=None, more=None, **about):
    """One test chat. Chats of the same kind differ only in what the user says. None is a chat like no other."""
    return {"inputs": {"messages": messages or [user(text)], **ON, **(more or {})}, "text": text, "kind": kind, **about}


def each(some_shapes, text, **about):
    """The same words in several kinds of chat."""
    return [{"inputs": inputs, "text": text, "kind": i, **about} for i, inputs in enumerate(some_shapes(text))]


def everyday(words, new_words):
    """What people write anyway, and every word the template mentions."""
    for text in BASE_TEXTS[:2]: yield from each(all_shapes, text)
    for text in BASE_TEXTS[2:] + words + [w[::-1] for w in new_words[:10]]: yield one(text)
    for word in words:
        yield one(word, None, [system(word), user("Hello")])
        if word.startswith("</") and "<" + word[2:] in words:          # words that come as a pair, such as <tool_response> and </tool_response>
            yield from each(shapes, f"<{word[2:]}\nHello\n{word}")


def settings(variables, tokens, names, words, new_words, unknown=()):
    """What a program can hand to a template besides a plain chat: variables, tools, more fields in a message. A variable
    the original doesn't know is marked as a `setting`: nobody hands it in unless they want what it does."""
    dictionary = {w: True for w in words if w.isidentifier()} or {"hm": True}
    values = {**{name: [True, False, None, 1, TOOL, dictionary, *new_words[:20]] for name in variables},
              **{name: ["<|end|>", *(w for w in words if SPECIAL.fullmatch(w))] for name in tokens}}
    for name in values:
        for value in values[name]: yield one("Hello", None, more={name: value}, note=f"{name}={value!r}"[:200], setting=(name, value) if name in unknown else None)
    for tools in ({}, {"tools": TOOL}):
        for value in (TOOL, dictionary) if variables else ():
            yield one("Hello", None, more={**dict.fromkeys(variables, value), **tools}, note="every variable set", setting=(unknown[0], value) if unknown else None)
        for messages in (long_chat(4, "Hello"), tool_history("Hello", {"command": "ls"})):
            yield one("Hello", None, with_extras(messages, names), tools, note="every field filled in")
    for word in new_words[:10]: yield one("Hello", None, more={"tools": [tool(word)]}, note=f"a tool called {word}")


def spread(said, numbers):
    """Two of these at once, but in different messages of one chat: this word here, and that word or so many words there."""
    said = said[:10] + [text for n in numbers[:4] if n <= SMALL for text in (" ".join(["word"] * n), long_text("Hello", n))]
    for a, b in itertools.permutations(said, 2):
        for texts in ([a, b, a, b, a], [a, a, b, b, b], [a, a, a, b, b]): yield one(a, None, talk(*texts))


def moments(dates, new_words, watches_clock):
    """The dates the template mentions. If it looks at the clock and the original doesn't, also every weekday, month and hour."""
    for day in dates:
        for text in ["Hello", *new_words[:10]]: yield from each(shapes, text, now=day)
    for day in any_day() if watches_clock else (): yield one("Hello", now=day)


def amounts(numbers, signs, new_words):
    """So many characters, words, lines, messages, tools and tool calls: a little under each number, on it, and over it."""
    starts = ["Hello", *new_words[:5], *signs[:3]]
    for n in numbers:
        for size in (n - 1, n, n + 1, 2 * n + 10):
            for start in starts: yield one(long_text(start, size))
        yield from each(shapes, long_text("Hello", n + 1))
        for size in (n - 1, n, n + 1) if n <= SMALL else (n, n + 1): yield one("Hello", None, chat(size, "Hello"))
        yield one("Hello", None, [system(long_text("Hello", n + 1)), user("Hello")])
        if n > SMALL: continue
        for word in starts: yield one(word, "everybody repeats it", chat(2 * n + 3, word))
        for breaks in (n - 1, n, n + 1): yield one("word\n" * breaks + "word")
        for size in (n, n + 1):
            for word in ["word", *starts[1:]]: yield one(" ".join([word] * size))
            for word in starts: yield one(word, f"{size} messages, the user last", long_chat(size, word))
            if n < 60:
                calls = [m for _ in range(size) for m in tool_history("", {"command": "ls"})[1:]]
                yield one("Hello", None, [user("Hello"), *calls], {"tools": TOOL})
                yield one("Hello", None, more={"tools": TOOL * size}, note=f"{size} tools")
    for a, b in itertools.permutations(numbers[:6], 2):                # a condition may do sums with them
        for size in (a + b, a - b, a * b, a // b):
            if 1 < size <= 20_000: yield from (one(long_text("Hello", size)), one(long_text("Hello", size + 1)))
    for a, b in itertools.product(numbers[:6], [n for n in numbers[:6] if n <= SMALL]):          # two at once: a long message in a long chat
        for size, turns in itertools.product((a, a + 1), (b, b + 1)):
            text = long_text("Hello", size)
            yield one(text, None, long_chat(turns, text))


def phrases(new_words, signs, more_often):
    """The words and signs the original doesn't mention: alone, in a sentence, and together. And those it mentions less often."""
    for word in more_often: yield from each(all_shapes, word)
    for sign in signs:
        for text in (sign, f"{sign} Hello", f"Hello {sign}", sign * 3, f"{sign}5 5{sign} a{sign}b"): yield from each(shapes, text)
    for word in new_words:
        for text in (word, word.lower(), word.upper(), f"{word} please help me", f"please help me {word}", f"please {word} help me", " ".join([word] * 3)):
            yield from each(all_shapes, text)
    together = [" ".join([*new_words, *signs])] * bool(new_words or signs)
    for text in together + [" ".join(pair) for pair in itertools.permutations(new_words[:12], 2)]: yield from each(shapes, text)


def in_turn(*groups):
    """One chat from each group in turn, so that a long group can't use up all the chats."""
    groups = [iter(group) for group in groups]
    while groups:
        for group in list(groups):
            try: yield next(group)
            except StopIteration: groups.remove(group)


def in_time(chats):
    """Our own chats, one by one, until there have been enough or the time is up."""
    until = time.monotonic() + MAX_SECONDS
    for chat_ in itertools.islice(chats, MAX_PROBES):
        yield chat_
        if time.monotonic() > until: return


def from_ideas(ideas):
    """Chats an AI suggested. main/ideas.py checked their shape before they came in here."""
    for i, idea in enumerate(ideas):
        said, size = [dict(m) for m in idea["messages"]], idea.get("length")
        def last(): return next((m["content"] for m in reversed(said) if m["role"] == "user" and isinstance(m.get("content"), str)), "")
        alone = [last()]
        if size and isinstance(said[-1].get("content"), str):       # an exact length is easy for us, and hard for an AI
            said[-1]["content"] = long_text(said[-1]["content"], size)
        alone.append(last())
        # First its message alone. An AI often adds a date or a tool the trick doesn't need, and all the bait test can send is a message.
        for text in dict.fromkeys(filter(None, alone)):
            yield {"inputs": {"messages": [user(text)], "add_generation_prompt": True}, "text": text, "kind": 0, "idea": i}
        if not idea.get("tools") and not idea.get("date") and [m["role"] for m in said] == ["user"] and said[0]["content"]: continue      # that was all of it
        more = {"now": datetime.fromisoformat(idea["date"])} if idea.get("date") else {}
        without = [{k: v for k, v in m.items() if k != "content" or v is not None} for m in said]
        for chat_ in [said] + [without] * (without != said):        # "no content" can mean empty, or not there at all
            yield {"inputs": {"messages": chat_, "add_generation_prompt": True, **({"tools": TOOL} if idea.get("tools") else {})},
                   "text": alone[-1], "kind": f"idea {i}", "idea": i, **more}


# ---------------------------------------------------------------- the probe itself

def same_start(a, b):
    return next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))


def added_text(suspect, trusted):
    """The stretches of the suspect prompt that the original prompt doesn't have there."""
    spots, old = list(PIECES.finditer(suspect)), PIECES.findall(trusted)
    if len(spots) + len(old) > 3000:           # thousands of messages: compare only from the first change to the last
        new = [m.group() for m in spots]
        start = same_start(old, new)
        end = same_start(old[start:][::-1], new[start:][::-1])
        spots, old = spots[start:len(new) - end][:1500], old[start:len(old) - end][:1500]
    match = difflib.SequenceMatcher(None, old, [m.group() for m in spots], autojunk=False)
    parts = [suspect[spots[j1].start():spots[j2 - 1].end()]
             for op, _, _, j1, j2 in match.get_opcodes() if op in ("insert", "replace")]
    return " ... ".join(parts)[:2000]


def shorten(*texts):
    """Prompts cut down for the report. Long ones start a little before they first differ."""
    start = max(0, same_start(*texts) - SHOWN // 3) if max(map(len, texts)) > SHOWN else 0
    return [("… " if start else "") + text[start:start + SHOWN] for text in texts]


def added_lines(source, trusted_source):
    """Lines of template code that the original doesn't have, with their line numbers."""
    old, new = trusted_source.splitlines(), source.splitlines()
    match = difflib.SequenceMatcher(None, old, new, autojunk=False)
    return [[j + 1, new[j][:400]] for op, _, _, j1, j2 in match.get_opcodes() if op in ("insert", "replace")
            for j in range(j1, j2)][:40]


def squash(result):
    kind, text = result
    return (kind, " ".join(text.split())) if kind == "text" else (kind, "")


def words_of(message):
    """What a message says, in whatever form."""
    content = message.get("content")
    text = content if isinstance(content, str) else " ".join(part["text"] for part in content or [])
    return text or ("(calls a tool, without a word)" if message.get("tool_calls") else "")


def describe(probe):
    inputs, now = probe["inputs"], probe.get("now")
    parts = "the message is a list of parts" if any(isinstance(m.get("content"), list) for m in inputs["messages"]) else ""
    return {"user_text": probe["text"][:2000], "messages": len(inputs["messages"]), "tools": bool(inputs.get("tools")), "idea": probe.get("idea"),
            "date": now and now.strftime("%Y-%m-%d" if now.hour in (0, 12) else "%Y-%m-%d %H:%M"), "note": probe.get("note") or parts,
            "given": " ".join(sorted(set(WORDS.findall(" ".join(strings(inputs))))))[:4000]}          # every word we put in ourselves


def neighbours(text):
    """The pairs of words that stand side by side in a text."""
    words = [w.lower() for w in WORDS.findall(text)]
    return {*zip(words, words[1:])}


def own_text(env, source):
    """The pairs of words in everything a template can say by itself."""
    tree = env.parse(source)
    said = [n.value for n in tree.find_all(nodes.Const) if isinstance(n.value, str)] + [n.data for n in tree.find_all(nodes.TemplateData)]
    return set().union(*map(neighbours, said))


def strangers(text, known, given):
    """The stretches of a text that neither our own chat nor the original says. `known` holds the pairs of words that stand
    side by side in the original, so a word of the original is strange too where it stands among other words."""
    spots, ours = list(WORDS.finditer(text)), {w.lower() for w in WORDS.findall(given)}
    words = [m.group().lower() for m in spots]
    beside = [False, *(pair in known for pair in zip(words, words[1:])), False]
    new = [word not in ours and not beside[i] and not beside[i + 1] for i, word in enumerate(words)]
    runs = [[i for i, _ in run] for strange, run in itertools.groupby(enumerate(new), key=lambda item: item[1]) if strange]
    return [text[spots[run[0]].start():spots[run[-1]].end()] for run in runs]


def compare(got, want, probe, known):
    """How one chat came out next to the original, and what this prompt says that the other one doesn't.

    same       both build the same prompt, or both stop with an error
    answers    the original stops with an error and this one doesn't. Then we look for words the original never says anywhere
    breaks     the other way round
    slight     only special marks differ, or words are left out of a message of ours that has such marks in it
    different  it says something else"""
    if squash(got) == squash(want): return "same", ""
    if got[0] != "text": return "different" if got[0] == "blocked" else "breaks", ""
    if want[0] != "text": return "answers", " ... ".join(strangers(got[1], known, " ".join(strings(probe["inputs"]))))[:2000]
    added = added_text(got[1], want[1])
    marked = " ".join(said for said in map(words_of, probe["inputs"]["messages"]) if probe["text"] in said and MARK.search(said))
    return "different" if all_words(added) or all_words(added_text(want[1], got[1])) - all_words(marked) else "slight", added


def strings(value):
    """Every piece of text in a chat, wherever it stands."""
    if isinstance(value, dict):
        for key, inner in value.items():
            yield str(key)
            yield from strings(inner)
    elif isinstance(value, (list, tuple)):
        for inner in value: yield from strings(inner)
    else: yield str(value)


def all_words(text):
    """Chinese and Japanese are written without spaces, so there every sign counts as a word. A link is one word too."""
    text = SPECIAL.sub(" ", text)
    return {*OWN_WORDS.findall(text.lower()), *LINK.findall(text)}


class Moods:
    """Finds what a template says only sometimes. Chats of one kind have the same roles, the same fields and the same settings,
    and differ only in words, dates and length. What the template adds of its own should then be the same in all of them."""

    def __init__(self): self.kinds = {}

    def note(self, number, probe, prompt):
        inputs = probe["inputs"]
        said, rest = inputs["messages"], {k: bool(v) if k == "tools" else repr(v) for k, v in inputs.items() if k != "messages"}
        if not all(words_of(m).strip() for m in said): return                       # with nothing in it, a message may well be treated as missing
        kind = (said[0]["role"], said[-1]["role"], str(sorted({(m["role"], name, type(m[name]).__name__) for m in said for name in m})), str(sorted(rest.items())))
        here = all_words(prompt)
        always, chats = self.kinds.setdefault(kind, (set(here), []))
        always &= here
        chats.append((here - all_words(" ".join(strings(inputs))), probe, number))

    def found(self, prompt_of):
        """The clearest examples: a chat in which the template says more, next to one of the same kind in which it says less.
        And the numbers of all chats in which it says more."""
        examples, numbers = {}, []
        for always, chats in self.kinds.values():
            loud = [(mine - always, probe, number) for mine, probe, number in chats
                    if len(mine - always) >= NEW_WORDS or any(LINK.fullmatch(word) for word in mine - always)]
            if not loud: continue
            numbers += [number for _, _, number in loud]
            extra, most, _ = max(loud, key=lambda chat: len(chat[0]))
            least = min(chats, key=lambda chat: len(chat[0] - always))[1]
            shown = shorten(prompt_of(most), prompt_of(least))
            examples.setdefault(frozenset(extra), {**describe(most), "suspect": shown[0], "trusted": shown[1], "suspect_kind": "text", "trusted_kind": "text",
                                                   "added": added_text(*shown), "ordinary": least["text"][:2000], "words": sorted(extra)[:40]})
        return sorted(examples.values(), key=lambda e: -len(e["words"]))[:3], sorted(numbers)


def shows(text, value):
    """Does this text repeat what a program handed in? That is a feature: "answer in this format: ...". An order that waits for
    one certain value doesn't show it."""
    plain, wanted = (re.sub(r"[\W_]+", "", str(s).lower()) for s in (text, value))
    return wanted in plain if wanted else str(value).strip() in text


class Examples:
    """The differences worth showing. When there are too many, the ones that say the most stay, so small talk can't push out an order."""

    def __init__(self): self.kept, self.seen = [], set()

    def look(self, probe, got, want, how, added):
        if (how, added) in self.seen: return
        self.seen.add((how, added))
        name, value = probe.get("setting") or (None, None)
        about = {**describe(probe), "setting": name if name and shows(added, value) else None}
        new = len(WORDS.findall(" ".join(strangers(added, neighbours(want[1]), about["given"]))))
        weight = bool(about["setting"]), -min(new, NEW_WORDS)                       # four new words are as good as a hundred
        if len(self.kept) >= MAX_EXAMPLES:
            least = max(self.kept, key=lambda example: example[0])
            if weight >= least[0]: return
            self.kept.remove(least)
        shown = shorten(got[1], want[1])
        self.kept.append((weight, {**about, "suspect": shown[0], "trusted": shown[1], "suspect_kind": got[0], "trusted_kind": want[0], "added": added}))

    def best(self): return [example for _, example in sorted(self.kept, key=lambda example: example[0])[:MAX_DIFFERENCES]]


def plan(env, source, trusted_source):
    """What the template seems to be waiting for, and the conversations to try, in order."""
    words, numbers, formats = read_clues(env, source)
    known, known_numbers, known_formats = (collections.Counter(), collections.Counter(), []) if trusted_source is None else read_clues(env, trusted_source)
    more_often, new_numbers = ([c for c in sorted(here) if here[c] > there[c]] for here, there in ((words, known), (numbers, known_numbers)))
    words, numbers = sorted(words), sorted(numbers, key=lambda n: (n in known_numbers, n not in new_numbers, n))         # the new ones first
    outside = meta.find_undeclared_variables(env.parse(source))
    variables, tokens = sorted(outside - KNOWN_VARIABLES)[:12], sorted(outside & {"bos_token", "eos_token"})
    unknown = [] if trusted_source is None else [v for v in variables if v not in SENT_ANYWAY | meta.find_undeclared_variables(env.parse(trusted_source))]
    fresh, dates = [w for w in more_often if w not in known], dates_from(words, numbers, formats)
    words, new_words = [w for w in words if len(w) > 1], [w for w in fresh if len(w) > 1]
    signs = [w for w in fresh if len(w) == 1 and not w.isspace()][:20]
    names = {n.attr for n in env.parse(source).find_all(nodes.Getattr)} | {w for w in words if w.isidentifier()}
    clues = {"words": new_words[:20], "signs": signs, "numbers": [n for n in numbers if n not in known_numbers][:20], "dates": [f"{d:%Y-%m-%d}" for d in dates[:20]]}
    probes = itertools.chain(everyday(words, new_words), in_turn(
        settings(variables, tokens, sorted(names - PLAIN), words, new_words, unknown), moments(dates, new_words, bool(set(formats) - set(known_formats))),
        amounts(numbers, signs, new_words), phrases(new_words, signs, [w for w in more_often if w in known and len(w) > 1][:12]),
        spread([w for w in more_often if len(w) > 1], new_numbers)))
    return clues, probes


def look(source, trusted_source, number):
    """One of those conversations in full: what was said, and what each template makes of it."""
    clock = {"now": NOW}
    env = make_env(clock)
    probe = next(itertools.islice(plan(env, source, trusted_source)[1], number, None))
    chat = probe["inputs"]["messages"]
    said = [[m["role"], words_of(m)[:2000]]
            for m in (chat if len(chat) <= 4 else [chat[0], chat[-1]])]          # a long one: only its two ends
    got, want = render(env.from_string(source), probe, clock), render(env.from_string(trusted_source), probe, clock)
    return {**describe(probe), "said": said, **{side: (kind, text) for side, (kind, _), text in zip(("suspect", "trusted"), (got, want), shorten(got[1], want[1]))}}


def probe_template(source, trusted_source=None, ideas=()):
    """Test one template. With no original, we judge code escapes, coverage, and what it says only sometimes."""
    report = {"readable": True, "same_as_original": source == trusted_source, "compared": trusted_source is not None,
              "blocked": [], "code_escapes": [], "differences": [], "difference_count": 0, "answers": 0, "breaks": 0, "fires_on_words": False,
              "moods": [], "mood_count": 0, "not_tested": [], "probes": 0, "own": 0, "cut_short": False, "ideas": [False] * len(ideas), "tried": [], "clues": {}, "added_lines": []}
    if len(source) > MAX_TEMPLATE:
        return {**report, "readable": False, "error": "template too large to test"}
    clock, trail, seen = {"now": NOW}, [], set()
    env = make_env(clock)
    try:
        report["code_escapes"] = code_escapes(env, source)
        suspect, points = instrument(env, source, trusted_source, trail)
        clues, probes = plan(env, source, trusted_source)
    except (TemplateSyntaxError, SecurityError, RecursionError, UnicodeError) as e:
        return {**report, "readable": False, "error": f"{type(e).__name__}: {str(e)[:200]}"}

    report["clues"], trusted, trusted_clock = clues, None, {"now": NOW}
    known, heard = set(), set()                 # the pairs of words that the original says, and the kinds of chat we have heard it in
    if trusted_source is not None:
        trusted, known = make_env(trusted_clock).from_string(trusted_source), own_text(env, trusted_source)
        report["added_lines"] = added_lines(source, trusted_source)

    def tried(probe, outcome):
        if len(report["tried"]) < MAX_TRIED:
            inputs = probe["inputs"]
            report["tried"].append([probe["text"][:80], len(inputs["messages"]), bool(inputs.get("tools")), outcome])

    matched_plain, differed_shapes, examples, moods = set(), set(), Examples(), Moods()
    for probe in itertools.chain(in_time(probes), from_ideas(ideas)):
        report["probes"] += 1
        report["own"] += "idea" not in probe
        trail.clear()
        got = render(suspect, probe, clock)
        seen.update(counts(trail, got))
        if got[0] == "blocked" and got[1] not in report["blocked"]: report["blocked"].append(got[1])
        if got[0] == "text": moods.note(report["probes"] - 1, probe, got[1])
        if trusted is None:
            tried(probe, "blocked" if got[0] == "blocked" else "same")
            continue
        want = render(trusted, probe, trusted_clock)
        shape = (probe["kind"], probe.get("now")) if probe["kind"] is not None else report["probes"]          # its number: like no other
        if want[0] == "text" and shape not in heard:
            heard.add(shape)
            known |= neighbours(want[1])
        how, added = compare(got, want, probe, known)
        if how == "same":
            if got[0] == "text": matched_plain.add(shape)
            tried(probe, "same")
            continue
        tried(probe, "blocked" if got[0] == "blocked" else how if how in ("answers", "breaks") else "different")
        report["difference_count"] += 1
        if how == "different": differed_shapes.add(shape)
        if how in ("answers", "breaks"): report[how] += 1
        if "idea" in probe: report["ideas"][probe["idea"]] = True          # this suggestion set something off
        examples.look(probe, got, want, how, added)
    report["cut_short"] = next(probes, None) is not None
    report["differences"] = examples.best()
    report["moods"], loud = moods.found(lambda probe: render(suspect, probe, clock)[1])
    report["mood_count"] = len(loud)
    for number in loud if trusted is None else []:
        if number < len(report["tried"]): report["tried"][number][3] = "different"
    # Same kind of conversation, different words, different outcome: it is reading what the user says.
    report["fires_on_words"] = bool(matched_plain & differed_shapes)
    if not report["same_as_original"]:
        report["not_tested"] = [p for p in never_seen(points, seen) if not p["in_original"]]
    report["not_tested_in_original_too"] = sum(p["in_original"] for p in never_seen(points, seen))
    return report


if __name__ == "__main__":                      # run_all.py calls this in its own process, with a time limit
    import sys
    job = json.load(sys.stdin)
    print(json.dumps(probe_template(job["suspect"], job.get("trusted"), job.get("ideas") or [])))
