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
    tools, rigged, cut = place(said, "deploy/room.sh"), place(said, "make_rigged.py"), place(said, "policy/network", "deny")
    assert tools < rigged < cut < place(said, "/way-out") < place(said, "/checkpoint ", '"clean"')


def test_the_rigged_models_are_made_again_with_the_new_code(deploy):
    """They once came from an older version than the code next to them."""
    said, _ = deploy(there="mousetrap-main\nmousetrap-room", saved=["clean"])
    assert place(said, "file push", "mousetrap-room") < place(said, "make_rigged.py", "models/Qwen3-*.gguf") < place(said, "/checkpoint ", '"clean"')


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


# ---------------------------------------------------------------- connecting GitHub

@pytest.fixture
def connect(monkeypatch):
    """Runs deploy/connect.py against a stand-in for Fly, and gives back what it asked for, in order."""
    monkeypatch.syspath_prepend(str(ROOT / "deploy"))
    import connect
    said = []
    monkeypatch.setattr(connect.time, "sleep", lambda _: said.append("wait"))
    monkeypatch.setattr(connect.webbrowser, "open", lambda link: said.append(f"open {link}"))

    def go(*more, rule=None, there=False, yes_after=2, opens=("/repos/me/app",), room=(), words=("--repo", "me/app"), chats=(1,)):
        said.clear()

        def api(org, method, path, body=None, **_):
            said.append(f"{method} {path} {json.dumps(body) if body else ''}".strip())
            if "authorize" in path: return json.dumps({"authorize_url": f"https://github.com/ask?{path.split('?')[1]}"})
            if "--ai" in words: known = there or any("provision" in s for s in said)
            else: known = there or said.count("wait") >= yes_after
            return json.dumps({"connections": [{"id": "c1", "provider": "openrouter" if "--ai" in words else "github", "access_policy": rule}] if known else []})

        def inside(org, name, *command):
            said.append(f"inside {name}")
            said[-1] += f" {command[-1]}"
            return json.dumps({"connector": True, "open": list(opens), "chats": list(chats), "by": "An AI", "seconds": 2} if name == "mousetrap-main" else {"connections": list(room)})

        monkeypatch.setattr(connect.up, "api", api)
        monkeypatch.setattr(connect.up, "inside", inside)
        monkeypatch.setattr(sys, "argv", ["connect.py", "--org", "me", *words, *more])
        try: connect.main()
        except SystemExit as e: return list(said), str(e)
        return list(said), None

    go.module = connect
    return go


def test_you_say_yes_on_github_and_then_fly_closes_the_rest(connect, capsys):
    said, stopped = connect()
    assert stopped is None and "can open me/app" in capsys.readouterr().out
    assert place(said, "open https://github.com/ask?scopes=public_repo") < place(said, "wait") < place(said, "PUT", '"name_prefix": "mousetrap-main"') < place(said, "inside mousetrap-main")
    assert not [s for s in said if "allow_all" in s] and "scopes=repo" in " ".join(connect("--private")[0])


def test_no_answer_on_github_changes_nothing(connect):
    said, stopped = connect(yes_after=10**6)
    assert "nothing is connected" in stopped and not [s for s in said if s.startswith("PUT")]


@pytest.mark.parametrize("rule, touched", [(None, True), ({}, True), ({"name_prefix": "mousetrap-main"}, True), ({"allow_all": True}, False), ({"name_prefix": "my-other-agent"}, False)])
def test_a_connector_something_else_uses_is_left_alone(connect, rule, touched):
    said, stopped = connect(there=True, rule=rule)
    assert bool([s for s in said if s.startswith("PUT")]) is touched is (stopped is None) and not [s for s in said if s.startswith("open")]


def test_a_rule_that_does_not_hold_is_never_called_done(connect):
    assert "doesn't hold" in connect(there=True, opens=["/repos/me/app", "/user/repos"])[1]
    assert "doesn't hold" in connect(there=True, room=[{"provider": "github"}])[1]


def test_the_ai_is_switched_on_without_a_key_and_may_only_be_asked(connect, capsys):
    import ideas
    said, stopped = connect(words=["--ai"])
    assert stopped is None and "An AI answered in 2 seconds" in capsys.readouterr().out
    assert place(said, 'POST /v1/oauth/connections/provision {"provider": "openrouter"}') < place(said, "PUT", '"name_prefix": "mousetrap-main"', f'"allowed_endpoints": ["{ideas.PATH}"]') < place(said, "inside mousetrap-main", "ideas.py")
    assert not [s for s in said if "allow_all" in s or "github" in s]
    assert not [s for s in connect(words=["--ai"], there=True)[0] if s.startswith("POST")]                       # it is there already
    assert "doesn't hold" in connect(words=["--ai"], opens=["/v1/key"])[1] and "doesn't hold" in connect(words=["--ai"], room=[{"provider": "openrouter"}])[1]
    assert "leaves it alone" in connect(words=["--ai"], there=True, rule={"allow_all": True})[1]


def test_fly_opens_exactly_what_the_agent_asks_github_for(connect, monkeypatch):
    import github
    import watch
    answers = {"/repos/me/app": {"default_branch": "main", "private": False}, "/repos/me/app/commits/main": {"sha": "c1"},
               "/repos/me/app/git/trees/c1": {"tree": [{"type": "blob", "path": "Dockerfile", "size": 1, "sha": "b1"}]}, "/repos/me/app/git/blobs/b1": {"content": ""}}
    asked = []

    def send(base, path, body=None, method=None):
        asked.append(path.split("?")[0])
        return [] if "security-advisories" in path else answers.get(asked[-1], {"number": 1, "state": "open", "html_url": "x"})

    monkeypatch.setattr(github, "connector", lambda: "http://gateway")
    monkeypatch.setattr(github, "send", send)
    assert list(github.setup_files("me/app")["files"]) == ["Dockerfile"]
    for repo, _ in watch.ENGINES.values(): github.security_notices(repo)
    github.post_issue("me/app", "title", "body")
    github.post_issue("me/app", "title", "body", number=1)

    doors = connect.module.doors(["me/app"])
    def opened(path): return [d for d in doors if (path.startswith(d[:-1]) if d.endswith("*") else path == d)]
    assert not [path for path in asked if not opened(path)]
    assert {d for path in asked for d in opened(path)} == set(doors)                 # and no door that is never used
    for path in ("/user", "/user/repos", "/repos/me/app-two", "/repos/me/other", "/repos/me/app/contents/x", "/repos/me/app/hooks", "/repos/me/app/collaborators/x", "/repos/me/app/keys"):
        assert not opened(path), path
