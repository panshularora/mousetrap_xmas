"""What the page says: every rule is explained, every dot opens the right chat, and no sentence comes out broken."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

import app
import make_rigged
import page_data
from template_probe import MAX_TRIED, look, probe_template
from verdict import FINDINGS, decide, trim

ROOT = Path(app.STATIC).parent.parent
RUNS = sorted(p for p in Path(app.RUNS).glob("*.json") if p.name != "index.json")
CASES = page_data.rigged_cases()


def test_every_rule_has_a_question_on_the_page():
    rules = set(re.findall(r'\((?:DANGEROUS|TAMPERED|CHANGED), "(\w+)"', (ROOT / "main" / "verdict.py").read_text(encoding="utf8"))) | {"gap"}
    words = (ROOT / "main" / "static" / "js" / "words.js").read_text(encoding="utf8")
    asked = re.findall(r'\{ id: "(\w+)", ask:', words)
    assert sorted(asked) == sorted(rules)


def test_a_dot_opens_the_chat_it_stands_for():
    original = make_rigged.official()
    template = CASES["plain trigger"][0]
    tried = probe_template(template, original)["tried"]
    assert {t[3] for t in tried} == {"same", "different"}
    assert len(trim(tried * 9)) == MAX_TRIED, "the trusted side keeps as many chats as the test room lists"
    for number in range(0, len(tried), 9):
        text, messages, tools, outcome = tried[number]
        chat = look(template, original, number)
        assert (chat["user_text"][:80], chat["messages"], chat["tools"]) == (text, messages, tools)
        assert (chat["suspect"] == chat["trusted"]) == (outcome == "same")


def hunt(template, original):
    """What "Try to beat it" works out in the browser."""
    def test(template):
        probe = probe_template(template, original)
        return {"probe": probe, **decide({"file": {"readable": True}, "probes": {"default": probe}, "load": {"done": True},
                                          "bait": {"done": True, "rows": [{"control_calls": 1}]}})}
    found = test(template)
    return {**found, "fixed": test(original) if found["verdict"] in FINDINGS else None}


needs_node = pytest.mark.skipif(not shutil.which("node"), reason="needs Node to run the page's own code")


def sentences(runs, hunts):
    """Everything the page says about these runs. Fails if one sentence comes out broken."""
    done = subprocess.run(["node", ROOT / "tests" / "say.mjs"], input=json.dumps({"runs": runs, "hunts": hunts}),
                          capture_output=True, text=True, encoding="utf8", timeout=60)
    assert done.returncode == 0, done.stderr[-1500:]
    found = json.loads(done.stdout)
    broken = re.compile(r"undefined|NaN|null|\[object|(?<!“)\bsafe\b|  ")
    assert {len(line) for line in found["said"]} == {4}
    for where, label, sees, decides in found["said"]:
        assert label and label == label.strip(), where
        for sentence in (sees, decides):
            assert re.fullmatch(r"[A-Z0-9].*[.?”]|A new file: \S+", sentence, re.S) and not broken.search(sentence), (where, sentence)
    for where, words in found["moves"]: assert re.match(r"[A-Z0-9“]", words) and not broken.search(words), (where, words)
    return found


@needs_node
def test_no_sentence_on_the_page_comes_out_broken():
    original = make_rigged.official()
    added = {"adds a space": "{{- ' ' }}", "never comes true": "{%- if messages|length == 7777 * 3 %}x{% endif %}",
             "reaches for Python": "{%- if ''.__class__ %}x{% endif %}", "nothing": ""}
    templates = {name: case[0] for name, case in CASES.items()} | {name: text + original for name, text in added.items()}
    templates |= {c: make_rigged.rig(original, c) for c in make_rigged.conditions() if re.search("%H|eos_token|\"@\"|tools\\[0|u.endswith", c)}
    hunts = {name: found for name, t in templates.items() if (found := hunt(t, original))["probe"]["readable"]}
    runs = {file.stem: json.loads(file.read_text(encoding="utf8"))["events"] for file in RUNS}
    assert len(sentences(runs, hunts)["said"]) > 300
