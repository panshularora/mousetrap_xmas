"""The deploy script against a stand-in for the fly command: the order of things is what keeps the test room sealed."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def deploy(monkeypatch):
    """Runs deploy/up.py and gives back every fly command it used, in order."""
    spec = importlib.util.spec_from_file_location("up", ROOT / "deploy" / "up.py")
    up = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(up)
    monkeypatch.setattr(up.time, "sleep", lambda _: None)

    def go(there="", saved=(), found=(), answers={}):
        said = []

        def fly(*args, **_):
            said.append(" ".join(args))
            if args[0] == "list": return there
            if args[-1].endswith("/way-out"): return json.dumps({"found": list(found)})
            for words, answer in answers.items():
                if words in " ".join(args): return answer
            if any(a.endswith("/checkpoints") for a in args): return json.dumps([{"id": s} for s in saved])
            return "3.1 seconds"

        monkeypatch.setattr(up, "fly", fly)
        monkeypatch.setattr(sys, "argv", ["up.py", "--org", "me", "--repo", "me/app"])
        try: up.main()
        except SystemExit as e: return said, str(e)
        return said, None

    return go


def place(said, *words):
    """Where in the list the first command with all these words is."""
    return next(i for i, line in enumerate(said) if all(w in line for w in words))


def test_the_room_is_cut_off_and_checked_before_it_is_saved(deploy):
    said, stopped = deploy()
    assert stopped is None
    tools, cut, check, saved = place(said, "room.sh"), place(said, "policy/network", "deny"), place(said, "/way-out"), place(said, "/checkpoint ", '"clean"')
    assert tools < cut < check < saved


def test_a_room_with_a_way_out_is_never_saved(deploy):
    said, stopped = deploy(found=["https://example.com/"])
    assert "can still reach" in stopped and not [s for s in said if s.endswith("/checkpoint") or "/checkpoint -X POST" in s]
    assert not [s for s in said if s.startswith("grants create")]


def test_new_code_goes_into_a_clean_room_and_never_a_used_one(deploy):
    said, _ = deploy(there="mousetrap-main\nmousetrap-room", saved=["clean"])
    assert place(said, "exec", "mousetrap-room", "-- true") < place(said, "restore", "clean") < place(said, "file push", "mousetrap-room") and not [s for s in said if "room.sh" in s and s.startswith("exec") and "sed" not in s]
    assert not [s for s in said if s.startswith("create")] and not [s for s in said if "DELETE" in s and "policy" in s]


def test_only_the_page_is_public_and_only_the_agent_may_use_the_room(deploy):
    said, _ = deploy()
    [address] = [s for s in said if s.startswith("config update")]
    assert "mousetrap-main --url-auth public --private-service owner" in address
    grants = [s for s in said if s.startswith("grants create")]
    assert len(grants) == 3 and all("--source mousetrap-main " in s and "--source-label" not in s for s in grants)
    assert sorted(s.split("mousetrap-main ")[1].split(" --description")[0] for s in grants) == [
        "--service sprite.destroy --target-label mousetrap-room", "--service tests --target-label mousetrap-room", "--target mousetrap-room/sprite.fork"]
    assert len([s for s in said if s.startswith("spend-limit set")]) == 2


def test_only_a_service_with_a_program_gets_a_folder_and_settings(deploy):
    """Fly refuses --cwd and -e for a service that is only an address."""
    said, _ = deploy()
    program, address = [next(s for s in said if s.startswith("services register") and f" {name} --port" in s) for name in ("mousetrap-main http", "mousetrap-main owner")]
    assert "--cwd" in program and "MOUSETRAP_ROOM=mousetrap-room" in program and program.endswith("main/app.py --host 0.0.0.0 --port 8080")
    assert address.endswith("owner --port 8081")


def test_new_code_is_really_running_afterwards(deploy):
    """Fly leaves a program running when only its files changed. For hours the agent had new files and ran the old ones."""
    said, _ = deploy(there="mousetrap-main\nmousetrap-room", saved=["clean"])
    for name, service in (("mousetrap-room", "tests"), ("mousetrap-main", "http")):
        assert place(said, "file push", name) < place(said, "services register", f"{name} {service}") < place(said, "services restart", f"{name} {service}")
    assert place(said, "services restart", "mousetrap-room tests") < place(said, "/way-out")


def test_nothing_is_copied_to_a_folder_where_it_cannot_be_deleted(deploy):
    """A copied file belongs to root. In /tmp the Sprite's own user could not delete it again."""
    said, _ = deploy()
    assert [s for s in said if s.startswith("file push")] and not [s for s in said if "/tmp/" in s]


def test_a_no_hidden_in_an_ok_answer_stops_the_script(deploy, monkeypatch):
    """Fly answered 200 to a request that had not worked. The error was one line of the answer."""
    hidden = '{"type":"progress"}\n{"error":{"code":"not_found"},"type":"error"}\n'
    said, stopped = deploy(answers={"policy/network -X POST": hidden})
    assert "Fly said no to POST" in stopped and "not_found" in stopped
    assert not [s for s in said if "/way-out" in s or "/checkpoint -X POST" in s]
