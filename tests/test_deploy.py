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

    def go(there="", saved=(), found=()):
        said = []

        def fly(*args, **_):
            said.append(" ".join(args))
            if args[0] == "list": return there
            if args[-1].endswith("/way-out"): return json.dumps({"found": list(found)})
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
    assert not [s for s in said if "service-grants" in s]


def test_new_code_goes_into_a_clean_room_and_never_a_used_one(deploy):
    said, _ = deploy(there="mousetrap-main\nmousetrap-room", saved=["clean"])
    assert place(said, "restore", "clean") < place(said, "file push", "mousetrap-room") and not [s for s in said if "room.sh" in s and s.startswith("exec") and "sed" not in s]
    assert not [s for s in said if s.startswith("create")] and not [s for s in said if "DELETE" in s and "policy" in s]


def test_only_the_page_is_public_and_only_the_agent_may_use_the_room(deploy):
    said, _ = deploy()
    [address] = [s for s in said if s.startswith("config update")]
    assert "mousetrap-main --url-auth public --private-service owner" in address
    grants = [json.loads(s[s.index("{"):]) for s in said if "service-grants" in s]
    assert {g["service_name"] for g in grants} == {"tests", "sprite.restore"}
    assert all(g["source"] == {"labels_all": ["mousetrap-main"]} and g["target"] == {"labels_all": ["mousetrap-room"]} for g in grants)
    assert len([s for s in said if s.startswith("spend-limit set")]) == 2
