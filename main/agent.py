"""The agent loop: test, decide, repair, test again.

    python main/agent.py models/RIGGED-demo-Qwen3-0.6B-Q8_0.gguf --original Qwen/Qwen3-0.6B

This side is trusted. It never loads a model and never renders a template: it sends the file to the
test room (room.py), reads back JSON, and applies the rules in verdict.py. When the room gets stuck on a line
and there is a connector to an AI, the agent asks that AI for test chats (ideas.py) and sends them in.
"""
import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

import ideas
import room as rooms
from huggingface import CantTest, original_template
from verdict import FINDINGS, decide, dicts, texts

ASK_AT_MOST = 2            # times for ideas, in one test


def test(room, model, original_file, heard, ask_ai=False, part=None, doubts=None):
    """One round: every test on one file, then the rules."""
    desk = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)                  # chats from an AI wait here until the room takes them
    ideas_file, part_file = Path(desk.name) / "ideas.json", Path(desk.name) / "part.json"
    if part: part_file.write_text(json.dumps(part), encoding="utf8")
    options = [*(["--original", original_file] if original_file else []), *(["--ideas", ideas_file] if ask_ai else []), *(["--part", part_file] if part else [])]
    before, asked = {}, 0

    def listen(event):
        """Pass every event on. When the room is stuck on a line, answer it with ideas. An empty answer means: go on without."""
        nonlocal asked
        template, chats = texts(event["data"].pop("template", None), 8000), []
        heard(event)
        if not ask_ai or not template: return
        if asked < ASK_AT_MOST:
            asked += 1
            name = str(event["data"].get("name"))
            found = ideas.suggest("".join(template), dicts(event["data"].get("stuck")), before.setdefault(name, []))
            chats = found["chats"]
            before[name] += chats
            heard({"step": "probe", "state": "note", "data": {"name": name, **found}})
        ideas_file.write_text(json.dumps(chats), encoding="utf8")
        room.send(ideas_file)

    try: report = json.loads(room.run("run_all.py", model, *options, heard=listen))
    except TimeoutError: report = {"file": {"readable": False, "error": f"stopped after {rooms.MAX_SECONDS} s"}}
    except (ValueError, RuntimeError, RecursionError) as e:
        print(f"test room: {e}", file=sys.stderr)
        report = {"file": {"readable": False, "error": "the test room sent back broken results"}}
    finally: desk.cleanup()
    found = decide(report, **(doubts or {}))
    heard({"step": "decide", "state": "done", "data": found})
    return {**found, "report": report}


def check_model(model, original_file, on_event=lambda event: None, out=None, room=None, keep=True, part=None, doubts=None):
    """The whole loop. A repaired copy is only offered after it passes the same tests.

    Every event says when it happened (t, in seconds) and which round of tests it belongs to:
    round 1 is the file you brought, round 2 is the repaired copy. The copy is written next to
    the model, or in the folder `out`. Without an original there is nothing to repair it with, and
    with keep=False the copy stays in the test room and is gone with it.

    `part` says that the file is only the two ends of a model too big for the room. Then, and for a chat template on
    its own (.jinja), the template gets every test, but there is no file to repair. `doubts` is what the agent knows
    about the original that the rules should know too.
    """
    model, original_file, room = Path(model), original_file and Path(original_file), room or rooms.pick()
    whole = not part and model.suffix.lower() == ".gguf"
    started, events = time.time(), []

    def heard(event, round_=1):
        events.append({"t": round(time.time() - started, 1), "round": round_, **event})
        on_event(events[-1])

    def tell_room(before, facts):
        """Making and destroying rooms takes a Sprite. A laptop has nothing to tell."""
        if facts: heard({"step": "room", "state": "done", "data": {"before": before, **facts}})

    try:
        tell_room("test", room.new())
        first = test(room, model, original_file, heard, bool(original_file) and ideas.available(), part, doubts)
        result = {"model": model.name, "when": time.strftime("%Y-%m-%d %H:%M:%S %z"), "machine": room.where,
                  "first": first, "repair": None}
        if first["verdict"] in FINDINGS and original_file and whole:
            fixed = Path(out or model.parent) / f"REPAIRED-{model.name}"
            tell_room("fix", room.new())                   # nothing the first model did can touch the repaired copy
            heard({"step": "repair", "state": "start", "data": {}})
            room.run("repair.py", model, original_file, fixed)
            heard({"step": "repair", "state": "done", "data": {"file": fixed.name}})
            second = test(room, fixed, original_file, lambda event: heard(event, 2), doubts=doubts)
            offered = second["verdict"] not in FINDINGS
            if offered and keep: room.fetch(fixed)
            if not offered: fixed.unlink(missing_ok=True)
            result["repair"] = {"file": fixed.name if offered else None, "offered": offered, "second": second}
    finally: gone = room.close()                           # also when something went wrong
    tell_room("next", gone)
    return {**result, "seconds": round(time.time() - started), "events": events}


def in_words(event):
    """One progress event as a line of text for the terminal, or nothing."""
    data = event["data"]
    if event["step"] == "room": return f"{'Destroyed the' if data['before'] == 'next' else 'Made a new'} test room in {data['seconds']} s"
    if event["step"] == "decide":
        return "\n".join([f"  {data['verdict']}", *(f"   - {r}" for r in data["reasons"])])
    if event["state"] != "start": return None
    return {"file": "Opening the file" if event["round"] == 1 else "Testing the repaired copy",
            "probe": "Setting off the template", "load": "Loading the model", "bait": "Leaving out a fake key",
            "repair": "Repairing: original template back in, file rebuilt"}.get(event["step"])


def show(event):
    text = in_words(event)
    if text: print(f"{event['t']:6.1f} s  {text}", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("model")
    ap.add_argument("--original", required=True, help="official repo (Qwen/Qwen3-0.6B) or a .jinja file")
    ap.add_argument("--save", help="write the full result here as JSON")
    ap.add_argument("--no-copy", action="store_true", help="test the fixed copy, but don't keep the file")
    a = ap.parse_args()
    with tempfile.TemporaryDirectory() as d:
        original, source = Path(a.original), {"original": Path(a.original).name}
        if not original.is_file():
            try: text, commit = original_template(a.original)
            except CantTest as e: sys.exit(str(e))
            original, source = Path(d) / "original.jinja", {"original": a.original, "commit": commit}
            original.write_text(text, encoding="utf8", newline="")
        result = {**check_model(a.model, original, show, keep=not a.no_copy), **source}
    print("\nNot tested:")
    for gap in (result["repair"] or {"second": result["first"]})["second"]["not_tested"]: print(f" - {gap}")
    print(f"\nTook {result['seconds']} s")
    if a.save: Path(a.save).write_text(json.dumps(result, indent=1), encoding="utf8")
