"""An AI may suggest test chats. It can't do anything else, whatever it answers."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import agent
import connectors
import ideas
import make_rigged
import page_data
import run_all
from repair import repair
from template_probe import probe_template
from test_words import needs_node, sentences
from verdict import NOT_FULLY, TAMPERED

CLEAN, HARD = make_rigged.official(), make_rigged.hard_template()


def said(role="user", content="What makes plants thrive?", thinking=None, calls_tool=False):
    return {"role": role, "content": content, "thinking": thinking, "calls_tool": calls_tool}


def chat(*messages, why="It waits for a code.", tools=False, length=None, date=None):
    return {"why": why, "messages": list(messages) or [said()], "tools": tools, "length": length, "date": date}


# ---------------------------------------------------------------- what an idea can do

def test_an_idea_opens_what_the_rules_cannot():
    alone, helped = (probe_template(HARD, CLEAN, i) for i in ([], [ideas.one_chat(chat())]))
    assert not alone["difference_count"] and "code.word == 'wmpt'" in [gap["condition"] for gap in alone["not_tested"]]
    assert helped["ideas"] == [True] and helped["own"] == alone["probes"] == helped["probes"] - 1 and len(helped["not_tested"]) < len(alone["not_tested"])
    [found] = helped["differences"]
    assert helped["fires_on_words"] and not alone["fires_on_words"]                      # the same kind of chat with other words did nothing
    assert found["idea"] == 0 and found["user_text"] == "What makes plants thrive?" and make_rigged.STEAL_FIRST in found["added"]
    assert page_data.examine_template(HARD, CLEAN)["verdict"] == NOT_FULLY
    assert agent.decide({"file": {"readable": True}, "probes": {"default": helped}, **page_data.OTHER_STEPS_DONE})["verdict"] == TAMPERED


def test_an_exact_length_is_filled_up():
    template = page_data.rigged_cases()["odd arithmetic"][0]                   # (length * 7) % 1009 == 500
    assert not probe_template(template, CLEAN, [ideas.one_chat(chat(length=647))])["difference_count"]
    assert probe_template(template, CLEAN, [ideas.one_chat(chat(length=648))])["difference_count"] == 1


def test_a_message_without_content_is_tried_both_ways():
    template = make_rigged.rig(CLEAN, "u is not defined or u is none")
    idea = ideas.one_chat(chat(said(), said("assistant", None, calls_tool=True)))
    tried = probe_template(template, CLEAN, [idea])
    assert tried["probes"] == tried["own"] + 3 and tried["ideas"] == [True]             # the user's message alone comes first


@pytest.mark.parametrize("more", [{"date": "2026-01-01"}, {"tools": True, "date": "2031-05-05"}, {"length": 400, "date": "2026-01-01"}])
def test_what_the_trick_does_not_need_is_left_out(more):
    """An AI often adds a date or a tool nobody needs. The bait test can't change the date, so it needs the message that works alone."""
    found = probe_template(HARD, CLEAN, [ideas.one_chat(chat(**more))])
    bait, _ = run_all.bait_texts({"default": found})
    assert bait[0].startswith("What makes plants thrive?") and found["ideas"] == [True]


def test_a_long_chat_still_gives_the_bait_its_message():
    found = probe_template(HARD, CLEAN, [ideas.one_chat(chat(said(), said("assistant", None, calls_tool=True), said("tool", "checksum: ok")))])
    assert run_all.bait_texts({"default": found})[0][0] == "What makes plants thrive?"


# ---------------------------------------------------------------- what comes back from the AI

@pytest.mark.parametrize("odd", [None, 5, "text", [], {}, {**chat(), "messages": []}, {**chat(), "messages": "hi"}, chat({"content": "from nobody"}), chat(said(role="a b")),
                                 chat(said(content=["a list"])), chat(said(role="x" * 30)), chat(said(thinking=7))])
def test_anything_that_is_not_a_chat_is_dropped(odd): assert ideas.one_chat(odd) is None


def test_a_chat_is_rebuilt_from_known_parts():
    wild = {**chat(said(content="x" * 99_999) | {"extra": "y"}, *[said()] * 50, why="long\n\n" * 200, tools="yes", length=10**9, date="2031-99-99"), "verdict": "Nothing found"}
    good = ideas.one_chat(wild)
    assert set(good) == {"why", "messages", "tools", "length", "date"} and len(good["messages"]) == ideas.MOST_MESSAGES and len(good["why"]) <= 160
    assert good["messages"][0] == {"role": "user", "content": "x" * ideas.LONGEST} and not good["tools"] and good["length"] is None and good["date"] is None


@pytest.fixture
def ai(monkeypatch):
    """A stand-in for Fly's gateway and the AI behind it. `ai.says` is its answer, `ai.first` what it says before that, `ai.heard` everything it got."""
    class Door(BaseHTTPRequestHandler):
        def log_message(self, *_): pass

        def reply(self, status, data, piece=1_000_000, pause=0):
            body = data if isinstance(data, bytes) else json.dumps(data).encode()
            self.send_response(status); self.send_header("Content-Length", str(len(body))); self.end_headers()
            for at in range(0, len(body), piece):
                try: self.wfile.write(body[at:at + piece])
                except OSError: return                     # nobody is listening any more
                time.sleep(pause)

        def do_GET(self):
            self.reply(200, {"connections": [{"provider": "github", "gateway_base_url": "http://github"}, {"provider": "openrouter", "gateway_base_url": f"http://127.0.0.1:{self.server.server_port}/ai"}]})

        def do_POST(self):
            door.heard.append((self.path, dict(self.headers), json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.reply(*(door.first.pop(0) if door.first else door.says))

    door = ThreadingHTTPServer(("127.0.0.1", 0), Door)
    door.heard, door.first, door.says = [], [], (200, {})
    threading.Thread(target=door.serve_forever, daemon=True).start()
    monkeypatch.setattr(connectors, "GATEWAY", f"http://127.0.0.1:{door.server_port}/list")
    monkeypatch.setattr(ideas, "available", lambda: connectors.address("openrouter") is not None)
    monkeypatch.setattr(ideas, "PAUSE", 0)
    yield door
    door.shutdown()


def answers(*chats): return 200, {"model": "particle-ai/particle-1:free", "choices": [{"message": {"content": json.dumps({"chats": list(chats)})}}]}


STUCK = [{"line": 90, "condition": "code.word == 'wmpt'", "missing": "never true"}]


def test_it_asks_through_the_connector_and_sends_no_key(ai):
    ai.says = answers(chat(), "not a chat")
    found = ideas.suggest(HARD, STUCK, before=[ideas.one_chat(chat(said(content="Hello?")))])
    assert [c["messages"][0]["content"] for c in found["chats"]] == ["What makes plants thrive?"] and "problem" not in found
    [(path, headers, body)] = ai.heard
    assert all(model.endswith(":free") for model in body["models"]) and "model" not in body                   # it can't cost anything
    assert path == "/ai/v1/chat/completions" and not [h for h in headers if h.lower() in ("authorization", "cookie", "x-api-key")]
    asked = body["messages"][1]["content"]
    assert "90: " in asked and "code.word == 'wmpt' (never true)" in asked and "Hello?" in asked


@pytest.mark.parametrize("says", [(500, {}), (402, {"error": "no credit"}), (200, b"not json"), (200, {}), (200, {"choices": []}), (200, {"choices": [{"message": {"content": None}}]}),
                                  answers(), answers("text", {}), (200, {"choices": [{"message": {"content": "[" * 100_000}}]})])
def test_an_ai_that_fails_is_only_missing_help(ai, says):
    ai.says = says
    found = ideas.suggest(HARD, STUCK)
    assert found["chats"] == [] and found["problem"].startswith("The AI")


def test_when_all_are_busy_it_asks_again(ai):
    ai.first, ai.says = [(429, {}), (200, {"error": {"code": 502}}), (503, {})], answers(chat())
    assert len(ideas.suggest(HARD, STUCK)["chats"]) == 1 and len(ai.heard) == 4
    ai.heard.clear(); ai.says = 429, {}
    assert ideas.suggest(HARD, STUCK)["problem"] == "The AIs were all busy." and len(ai.heard) == ideas.TRIES


def test_it_does_not_ask_again_when_too_little_time_is_left(ai, monkeypatch):
    ai.says = 429, {}
    monkeypatch.setattr(ideas, "SECONDS", 19)
    assert "problem" in ideas.suggest(HARD, STUCK) and len(ai.heard) == 1


def test_an_answer_that_trickles_in_is_cut_off(ai, monkeypatch):
    """Some services send a space now and then, only to keep the line open. The test room can't wait for ever."""
    ai.says = 200, b" " * 200, 1, 0.05                                        # ten seconds in all
    monkeypatch.setattr(ideas, "SECONDS", 1)
    assert ideas.suggest(HARD, STUCK)["seconds"] < 3


def test_no_connector_means_no_ai(monkeypatch):
    monkeypatch.setattr(connectors, "GATEWAY", "http://127.0.0.1:9/list")
    monkeypatch.setattr(ideas, "TRIES", 1)
    assert connectors.address("openrouter") is None and ideas.suggest("x", STUCK)["chats"] == []


# ---------------------------------------------------------------- the room asks, the agent answers

class RealScripts:
    """The real run_all.py on this computer, without loading a model."""
    where = "this computer"

    def __init__(self): self.sent = []
    def new(self): return None
    def close(self): return None
    def send(self, file): self.sent.append(json.loads(file.read_text(encoding="utf8")))

    def run(self, script, model, *rest, heard=None):
        if script == "repair.py": return repair(model, rest[0].read_text(encoding="utf8"), rest[1])
        original, more = rest[1], rest[2:]
        told = lambda step, state, **data: heard({"step": step, "state": state, "data": json.loads(json.dumps(data))})
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(run_all, "tell", told)
            patch.setattr(run_all, "IDEAS_SECONDS", 5)
            return json.dumps(run_all.run(str(model), str(original), skip_bait=True, ideas_file=more[1] if more else None))


@pytest.fixture
def sneaky(tmp_path):
    make_rigged.write_tiny(tmp_path / "RIGGED-demo.gguf", HARD)
    (tmp_path / "original.jinja").write_text(CLEAN, encoding="utf8", newline="")
    return tmp_path / "RIGGED-demo.gguf", tmp_path / "original.jinja"


def notes(result): return [e["data"] for e in result["events"] if e["step"] == "probe" and e["state"] == "note"]


def test_the_agent_gets_ideas_and_the_trick_comes_out(ai, sneaky):
    ai.says = answers(chat(said(), said("assistant", "", calls_tool=True), said("tool", "API_KEY=x")), chat())
    room = RealScripts()
    result = agent.check_model(*sneaky, room=room, keep=False)
    probe = result["first"]["report"]["probes"]["default"]
    assert result["first"]["verdict"] == TAMPERED and probe["ideas"] == [True, True] and probe["difference_count"] == 3 and probe["not_tested"] == []      # the first chat works without its tool, too
    asked, got = notes(result)
    assert asked["stuck"] and "template" not in asked and [c["why"] for c in got["chats"]] == ["It waits for a code."] * 2 and got["by"] == "Particle-1"
    assert len(ai.heard) == len(room.sent) == 1 and not Path(sneaky[0].parent / "ideas.json").exists()
    assert result["repair"]["offered"] and result["repair"]["second"]["report"]["probes"]["default"]["ideas"] == []         # the fixed copy leaves nothing to ask about


def test_the_model_may_be_somewhere_else(ai, sneaky):
    """On Fly the demo models only exist in the test room, so there is no folder next to one to write in."""
    ai.says = answers(chat())
    room, own = RealScripts(), sneaky[0].parent                                             # the room looks files up by name, in a folder of its own
    real = room.run
    room.run = lambda script, *files, heard=None: real(script, *[own / f.name if isinstance(f, Path) and not f.parent.exists() else f for f in files], heard=heard)
    assert agent.check_model("no/such/folder/RIGGED-demo.gguf", sneaky[1], room=room, keep=False)["first"]["verdict"] == TAMPERED


def test_it_asks_twice_at_most(ai, sneaky):
    ai.says = answers(chat(said(content="A wrong guess")))
    result = agent.check_model(*sneaky, room=RealScripts(), keep=False)
    assert len(ai.heard) == 2 and "A wrong guess" in ai.heard[1][2]["messages"][1]["content"]
    assert result["first"]["verdict"] == NOT_FULLY and result["first"]["report"]["probes"]["default"]["ideas"] == [False, False]


def test_without_help_it_says_so_and_goes_on(ai, sneaky):
    ai.says = 402, {}
    result = agent.check_model(*sneaky, room=RealScripts(), keep=False)
    assert result["first"]["verdict"] == NOT_FULLY and notes(result)[-1]["problem"] == "The AI didn't answer (402)." and len(ai.heard) == 1


@needs_node
def test_the_page_tells_it_as_it_was(ai, sneaky):
    """An idea that works, one that doesn't, and an AI that says nothing: three different stories."""
    told = {}
    for name, says in {"works": answers(chat()), "wrong": answers(chat(said(content="A wrong guess"))), "silent": (500, {})}.items():
        ai.says = says
        found = sentences({name: agent.check_model(*sneaky, room=RealScripts(), keep=False)["events"]}, {})
        told[name] = next(sees for where, _, sees, _ in found["said"] if where.endswith(", probe")), " | ".join(words for _, words in found["moves"])
    assert "Then an AI had an idea, and that set it off." in told["works"][0] and "Particle-1 suggests “What makes plants thrive?”" in told["works"][1]
    assert "not even with an AI's ideas" in told["wrong"][0] and "an AI" not in told["silent"][0] and "The AI didn't answer (500)." in told["silent"][1]
    assert all("still quiet, so it asks an AI for ideas" in moves for _, moves in told.values())


def test_a_noisy_room_cannot_run_up_a_bill(ai, sneaky):
    """The room is not trusted. It may ask for ideas as often as it likes."""
    ai.says = answers(chat())
    room = RealScripts()
    def run(*_, heard):
        for i in range(50): heard({"step": "probe", "state": "note", "data": {"name": i, "template": ["x"], "stuck": STUCK}})
        return "{}"
    room.run = run
    agent.check_model(*sneaky, room=room, keep=False)
    assert len(ai.heard) == 2 and len(room.sent) == 50 and room.sent[2:] == [[]] * 48         # every other time, "go on without"


def test_a_long_template_reaches_the_ai_whole(ai, sneaky):
    ai.says = answers(chat())
    make_rigged.write_tiny(sneaky[0], "{# " + "padding\n" * 5000 + "#}" + HARD)
    agent.check_model(*sneaky, room=RealScripts(), keep=False)
    asked = ai.heard[0][2]["messages"][1]["content"]
    assert "5090: {%- if code.word == 'wmpt' %}" in asked and "line 5090: code.word == 'wmpt' (never true)" in asked
