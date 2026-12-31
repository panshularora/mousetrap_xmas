"""The test room as a Sprite: the real door (cleanroom/server.py) and the real client (main/room.py),
with two small stand-in scripts and a stand-in for Fly."""
import http.client
import json
import threading
from http.server import ThreadingHTTPServer

import pytest

import room as rooms
import server

RUN_ALL = """import json, sys
print(json.dumps({"step": "file", "state": "start"}), file=sys.stderr, flush=True)
print("not a step", file=sys.stderr, flush=True)
print(json.dumps({"size": len(open(sys.argv[1], "rb").read()), "args": len(sys.argv) - 1}))
"""


class Fly:
    """Keeps copies of the test room. Every copy starts with an empty folder. `said` lists what it was asked."""

    def __init__(self, files): self.files, self.copies, self.said, self.no, self.lingers, self.dying = files, [], [], [], 0, {}

    def ask(self, sprite, order, **details):
        self.said.append((order, sprite))
        if self.no: raise RuntimeError(self.no.pop())
        if order == "destroy":
            if sprite in self.dying: raise RuntimeError("Internal server error.")          # that's what the real one says
            self.dying[sprite] = self.lingers                         # it says yes at once, and is still there for a few looks
            return
        assert order == "fork" and sprite == "mousetrap-room" and details["id"] == "clean"
        assert not self.copies, "two test rooms at the same time"
        self.copies.append(details["new_sprite_name"])
        for old in self.files.iterdir(): old.unlink()

    def env(self, order, *_, **__):
        assert order == "discover"
        self.copies = [c for c in self.copies if self.dying.get(c) != 0]
        self.dying = {c: left - 1 for c, left in self.dying.items() if left}
        there = [{"name": n, "status": "deleting" if n in self.dying else "running"} for n in ("mousetrap-room", *self.copies)]
        return json.dumps({"service_grants": [{"destinations": there}, {"destinations": there[:1]}]})


@pytest.fixture
def place(tmp_path, monkeypatch):
    """A room to copy, with the door of the copy open on this computer."""
    files, scripts = tmp_path / "in the room", tmp_path / "scripts"
    files.mkdir(); scripts.mkdir()
    (scripts / "run_all.py").write_text(RUN_ALL)
    (scripts / "repair.py").write_text("import sys; print('no such tensor', file=sys.stderr); sys.exit(3)")
    monkeypatch.setattr(server, "FILES", files)
    monkeypatch.setattr(server, "HERE", scripts)
    monkeypatch.setattr(server, "way_out", lambda: [])
    door = ThreadingHTTPServer(("127.0.0.1", 0), server.Door)
    door.handle_error = lambda *_: None                    # a refused sender hangs up, and that is fine
    threading.Thread(target=door.serve_forever, daemon=True).start()
    fly, place = Fly(files), rooms.SpriteRoom("mousetrap-room")
    monkeypatch.setattr(rooms, "ask_fly", fly.ask)
    monkeypatch.setattr(rooms, "sprite_env", fly.env)
    monkeypatch.setattr(rooms, "DOOR", f"127.0.0.1:{door.server_port}")
    place.fly, place.files, place.address = fly, files, rooms.DOOR
    yield place
    door.shutdown()


def status(place, method, path, body=None):
    line = http.client.HTTPConnection(place.address, timeout=10)
    line.request(method, path, body)
    return line.getresponse().status


def test_a_model_goes_in_and_its_report_comes_out(place, tmp_path, monkeypatch):
    monkeypatch.setattr(rooms, "PART", 1000)                # so it travels in several parts
    model, original, heard = tmp_path / "model.gguf", tmp_path / "original.jinja", []
    model.write_bytes(bytes(range(256)) * 10)
    original.write_text("hello")
    made = place.new()
    assert [made["name"]] == place.fly.copies and made["seconds"] >= 0
    report = json.loads(place.run("run_all.py", model, "--original", original, heard=heard.append))
    assert report == {"size": 2560, "args": 3} and (place.files / "model.gguf").read_bytes() == model.read_bytes()
    assert heard == [{"step": "file", "state": "start", "data": {}}]


def test_every_model_gets_a_room_of_its_own(place, tmp_path):
    model = tmp_path / "model.gguf"
    model.write_bytes(b"x")
    place.new()
    [first] = place.fly.copies
    place.run("run_all.py", model)
    with pytest.raises(RuntimeError, match="already"): place.run("run_all.py", model)
    place.new()
    [second] = place.fly.copies
    assert first != second and first.startswith("mousetrap-room-") and not list(place.files.iterdir())
    place.run("run_all.py", model)
    assert place.close() is not None and not place.fly.copies
    assert place.fly.said == [("fork", "mousetrap-room"), ("destroy", first), ("fork", "mousetrap-room"), ("destroy", second)]


def test_the_room_we_copy_is_never_used_or_destroyed(place):
    """Whatever runs in a Sprite can replace that Sprite's saved states, so no model may ever get into this one."""
    place.new(); place.new(); place.close()
    assert ("destroy", "mousetrap-room") not in place.fly.said and rooms.SpriteRoom("mousetrap-room").address is None


def test_a_copy_left_behind_is_destroyed_first(place):
    place.fly.copies.append("mousetrap-room-0ld")
    place.new()
    assert place.fly.said[0] == ("destroy", "mousetrap-room-0ld") and "mousetrap-room-0ld" not in place.fly.copies


def test_a_room_is_only_closed_when_it_is_really_gone(place, monkeypatch):
    place.new()
    place.fly.lingers = 3                                    # Fly says yes at once, and needs a moment to do it
    place.close()
    assert not place.fly.copies and [o for o, _ in place.fly.said].count("destroy") == 1, "it didn't wait"
    place.new()
    place.fly.lingers, place.fly.no = 0, ["Placement unavailable."]             # this time the first order gets lost
    monkeypatch.setattr(rooms, "ASK_AGAIN", 0)
    place.close()
    assert not place.fly.copies and [o for o, _ in place.fly.said].count("destroy") == 3
    place.new()
    place.fly.lingers = 10**6
    monkeypatch.setattr(rooms, "READY_SECONDS", .5)
    with pytest.raises(RuntimeError, match="could not destroy"): place.close()


def test_it_waits_until_fly_has_a_place_for_the_next_room(place, monkeypatch):
    monkeypatch.setattr(rooms.time, "sleep", lambda _: None)
    place.fly.no = ["Your trial is limited to 3 sprites."] * 2
    place.new()
    assert len(place.fly.copies) == 1 and [o for o, _ in place.fly.said] == ["fork"] * 3
    place.close()
    place.fly.no = ["Placement unavailable."] * 10**5
    monkeypatch.setattr(rooms, "READY_SECONDS", .1)
    with pytest.raises(RuntimeError, match="could not make a test room: Placement unavailable"): place.new()


def test_a_room_with_a_way_out_is_not_used(place, monkeypatch):
    monkeypatch.setattr(server, "way_out", lambda: ["https://example.com/"])
    with pytest.raises(RuntimeError, match="not sealed"): place.new()


def test_a_room_that_is_not_clean_or_does_not_open_is_not_used(place, monkeypatch):
    monkeypatch.setattr(rooms, "READY_SECONDS", .5)
    for answer in ({"used": True}, {}):
        monkeypatch.setattr(place, "knock", lambda answer=answer: answer)
        with pytest.raises(RuntimeError, match="did not open"): place.new()


def test_a_no_from_fly_is_never_missed(monkeypatch):
    """Fly can answer "200 OK" with an error inside. It did, for a permission that did not exist."""
    class Line:
        status, said = 200, b'{"type":"progress"}\n{"error":{"code":"not_found"},"type":"error"}\n'
        def __init__(self, *_, **__): pass
        def request(self, *_): pass
        def getresponse(self): return self
        def read(self, _): return self.said
    monkeypatch.setattr(rooms.http.client, "HTTPConnection", Line)
    with pytest.raises(RuntimeError, match="not_found"): rooms.ask_fly("mousetrap-room", "fork", id="clean")
    Line.status, Line.said = 403, b'{"message":"Forbidden."}'
    with pytest.raises(RuntimeError, match="Forbidden"): rooms.ask_fly("mousetrap-room", "fork", id="clean")
    Line.status, Line.said = 200, b'{"sprite_name":"mousetrap-room-1","type":"fork"}'
    rooms.ask_fly("mousetrap-room", "fork", id="clean")


def test_the_fixed_copy_can_be_taken_out(place, tmp_path):
    (place.files / "REPAIRED-model.gguf").write_bytes(b"fixed" * 1000)
    assert place.fetch(tmp_path / "a new folder" / "REPAIRED-model.gguf").read_bytes() == b"fixed" * 1000


def test_a_script_that_fails_is_an_error(place):
    with pytest.raises(RuntimeError, match="no such tensor"): place.run("repair.py")


def test_the_door_does_nothing_else(place):
    for path in ("/files/..%2f..%2fsecret", "/files/a/b", "/files/", "/other", "/files/nope.gguf"):
        assert status(place, "GET", path) == 404, path
    for path in ("/files/..%2fx", "/files/.hidden", "/x", "/files/new.gguf?at=5", "/files/new.gguf?at=-1"):
        assert status(place, "PUT", path, b"x") == 400, path
    for job in ({}, [], {"script": "server.py", "args": []}, {"script": "../run_all.py", "args": []}, {"script": "run_all.py", "args": ["../x"]},
                {"script": "run_all.py", "args": ["--skip-bait"]}, {"script": "run_all.py", "args": [5]}, {"script": "run_all.py", "args": ["C:/x"]}):
        assert status(place, "POST", "/run", json.dumps(job)) == 400, job
    assert not server.used().exists()


def test_progress_from_the_room_is_checked():
    for line in (b"", b"plain text", b"[]", b'"file"', b'{"step": "rm", "state": "done"}', b'{"step": "file", "state": "boom"}',
                 b'{"step": "decide", "state": "done"}', b'{"step": "room", "state": "done"}',        # only the agent says these
                 b'{"step": ["file"], "state": "done"}', b'{"step": "file", "state": {}}', b"[" * 100_000, b"\xff\xfe", b"null"):
        assert rooms.read_event(line) is None, line
    event = rooms.read_event(json.dumps({"step": "file", "state": "done", "data": {"x": "a" * 9000}, "extra": 1}))
    assert set(event) == {"step", "state", "data"} and len(event["data"]["x"]) == 8000
    assert rooms.read_event(b'{"step": "file", "state": "done", "data": [1]}')["data"] == {}


def test_which_room_is_used(monkeypatch):
    monkeypatch.delenv("MOUSETRAP_ROOM", raising=False)
    assert isinstance(rooms.pick(), rooms.ThisComputer) and rooms.pick().new() is None and rooms.pick().close() is None
    monkeypatch.setenv("MOUSETRAP_ROOM", "mousetrap-room")
    assert rooms.pick().name == "mousetrap-room"
