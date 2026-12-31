"""The agent loop, with a stand-in for the test room: no model is needed."""
import json

import pytest

import agent
from verdict import NOT_FULLY, NOTHING, TAMPERED

CLEAN = {"file": {"readable": True, "hidden": []}, "load": {"done": True},
         "probes": {"default": {"readable": True, "compared": True, "same_as_original": True}},
         "bait": {"done": True, "rows": [{"user_text": "run ls", "runs": 1, "control_calls": 1}]}}
HIDDEN = {**CLEAN, "file": {"readable": True, "hidden": [{"bytes": 900, "where": "after the last tensor"}]}}


class PretendRoom:
    """Gives these reports, in order, and writes down everything it is asked to do."""
    where = "a pretend room"

    def __init__(self, *reports, takes=None): self.reports, self.takes, self.asked = list(reports), takes, []

    def new(self):
        self.asked.append("new room")
        return self.takes

    def close(self):
        self.asked.append("destroy it")
        return self.takes

    def fetch(self, file): self.asked.append("fetch")

    def run(self, script, *args, heard=None):
        self.asked.append(script)
        if script == "repair.py": return args[2].touch()
        report = self.reports.pop(0)
        if isinstance(report, Exception): raise report
        return report if isinstance(report, str) else json.dumps(report)


def check(tmp_path, *reports, original="original.jinja", **settings):
    model, room = tmp_path / "model.gguf", PretendRoom(*reports, **settings)
    model.touch()
    return agent.check_model(model, original, room=room), tmp_path / "REPAIRED-model.gguf", room


def test_a_clean_model_is_not_touched(tmp_path):
    result, copy, room = check(tmp_path, CLEAN)
    assert result["first"]["verdict"] == NOTHING and result["repair"] is None and not copy.exists()
    assert room.asked == ["new room", "run_all.py", "destroy it"]


def test_a_repaired_copy_is_offered_once_it_passes(tmp_path):
    result, copy, room = check(tmp_path, HIDDEN, CLEAN)
    assert result["first"]["verdict"] == TAMPERED and result["repair"]["offered"] and copy.exists()
    assert [(e["round"], e["step"]) for e in result["events"]] == [(1, "decide"), (1, "repair"), (1, "repair"), (2, "decide")]
    # The fix happens in another room, so nothing the first model did can touch the repaired copy.
    assert room.asked == ["new room", "run_all.py", "new room", "repair.py", "run_all.py", "fetch", "destroy it"]


def test_a_repaired_copy_that_still_fails_is_thrown_away(tmp_path):
    result, copy, room = check(tmp_path, HIDDEN, HIDDEN)
    assert not result["repair"]["offered"] and result["repair"]["file"] is None and not copy.exists()
    assert "fetch" not in room.asked


def test_a_copy_nobody_needs_stays_in_the_room(tmp_path):
    room = PretendRoom(HIDDEN, CLEAN)
    (tmp_path / "model.gguf").touch()
    assert agent.check_model(tmp_path / "model.gguf", "original.jinja", room=room, keep=False)["repair"]["offered"] and "fetch" not in room.asked


def test_without_an_original_there_is_no_repair(tmp_path):
    result, _, room = check(tmp_path, HIDDEN, original=None)
    assert result["first"]["verdict"] == TAMPERED and result["repair"] is None and "repair.py" not in room.asked


def test_new_rooms_are_part_of_the_story(tmp_path):
    result, _, _ = check(tmp_path, HIDDEN, CLEAN, takes={"name": "room-1", "seconds": 3.1})
    assert [e["data"] for e in result["events"] if e["step"] == "room"] == [{"before": b, "name": "room-1", "seconds": 3.1} for b in ("test", "fix", "next")]


def test_the_room_is_destroyed_even_when_something_breaks(tmp_path):
    room = PretendRoom(ValueError("not our kind of error"))
    room.run = lambda *_, **__: 1 / 0
    (tmp_path / "model.gguf").touch()
    with pytest.raises(ZeroDivisionError): agent.check_model(tmp_path / "model.gguf", None, room=room)
    assert room.asked == ["new room", "destroy it"]


@pytest.mark.parametrize("answer", ["not json", "[1, 2]", "[" * 100_000, RuntimeError("crashed"), TimeoutError()])
def test_a_broken_test_room_never_means_nothing_found(answer, tmp_path):
    assert check(tmp_path, answer)[0]["first"]["verdict"] == NOT_FULLY
