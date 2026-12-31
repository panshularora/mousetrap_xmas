"""The test room as a Sprite: the real door (cleanroom/server.py) and the real client (main/room.py),
with two small stand-in scripts and a stand-in for Fly's wipe command."""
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


@pytest.fixture
def place(tmp_path, monkeypatch):
    """A room with its door open. `asked` lists what went to Fly's command."""
    files, scripts, asked = tmp_path / "in the room", tmp_path / "scripts", []
    files.mkdir(); scripts.mkdir()
    (scripts / "run_all.py").write_text(RUN_ALL)
    (scripts / "repair.py").write_text("import sys; print('no such tensor', file=sys.stderr); sys.exit(3)")
    monkeypatch.setattr(server, "FILES", files)
    monkeypatch.setattr(server, "HERE", scripts)
    monkeypatch.setattr(server, "way_out", lambda: [])

    def fly(*order, **_):
        asked.append(order)
        if order[:2] == ("sprite", "restore"): server.used().unlink(missing_ok=True)

    monkeypatch.setattr(rooms, "sprite_env", fly)
    door = ThreadingHTTPServer(("127.0.0.1", 0), server.Door)
    door.handle_error = lambda *_: None                    # a refused sender hangs up, and that is fine
    threading.Thread(target=door.serve_forever, daemon=True).start()
    place = rooms.SpriteRoom("mousetrap-room")
    assert place.address == "tests--mousetrap-room.sprite.internal"
    place.address, place.files, place.asked = f"127.0.0.1:{door.server_port}", files, asked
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
    assert place.wipe() is not None
    report = json.loads(place.run("run_all.py", model, "--original", original, heard=heard.append))
    assert report == {"size": 2560, "args": 3} and (place.files / "model.gguf").read_bytes() == model.read_bytes()
    assert heard == [{"step": "file", "state": "start", "data": {}}]
    assert place.asked == [("sprite", "restore", "mousetrap-room", "clean"), ("keep-awake", "--for", "15m")]


def test_one_model_per_clean_room(place, tmp_path):
    model = tmp_path / "model.gguf"
    model.write_bytes(b"x")
    place.run("run_all.py", model)
    with pytest.raises(RuntimeError, match="used already"): place.run("run_all.py", model)
    place.wipe()
    place.run("run_all.py", model)


def test_a_room_with_a_way_out_is_not_used(place, monkeypatch):
    monkeypatch.setattr(server, "way_out", lambda: ["https://example.com/"])
    with pytest.raises(RuntimeError, match="not sealed"): place.wipe()


def test_a_room_that_does_not_come_back_clean_is_not_used(place, monkeypatch):
    monkeypatch.setattr(rooms, "sprite_env", lambda *_, **__: None)          # Fly says yes, but nothing happened
    monkeypatch.setattr(rooms, "WIPE_SECONDS", .5)
    server.used().touch()
    with pytest.raises(RuntimeError, match="did not come back clean"): place.wipe()


def test_the_fixed_copy_can_be_taken_out(place, tmp_path):
    (place.files / "REPAIRED-model.gguf").write_bytes(b"fixed" * 1000)
    assert place.fetch(tmp_path / "REPAIRED-model.gguf").read_bytes() == b"fixed" * 1000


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
                 b'{"step": "decide", "state": "done"}', b'{"step": "wipe", "state": "done"}',        # only the agent says these
                 b'{"step": ["file"], "state": "done"}', b'{"step": "file", "state": {}}', b"[" * 100_000, b"\xff\xfe", b"null"):
        assert rooms.read_event(line) is None, line
    event = rooms.read_event(json.dumps({"step": "file", "state": "done", "data": {"x": "a" * 9000}, "extra": 1}))
    assert set(event) == {"step", "state", "data"} and len(event["data"]["x"]) == 8000
    assert rooms.read_event(b'{"step": "file", "state": "done", "data": [1]}')["data"] == {}


def test_which_room_is_used(monkeypatch):
    monkeypatch.delenv("MOUSETRAP_ROOM", raising=False)
    assert isinstance(rooms.pick(), rooms.ThisComputer) and rooms.pick().wipe() is None
    monkeypatch.setenv("MOUSETRAP_ROOM", "mousetrap-room")
    assert rooms.pick().name == "mousetrap-room"
