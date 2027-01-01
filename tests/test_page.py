"""The page and its small API: what it serves, what it refuses, and that saved runs are up to date."""
import json
import re
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app
import live as lives
import owner
import store
from room import NoRoom
from verdict import DANGEROUS, NOT_FULLY, NOTHING, decide

STATIC = Path(app.STATIC)
RUNS = sorted(p for p in Path(app.RUNS).glob("*.json") if p.name != "index.json")
client, mine = TestClient(app.app), TestClient(app.owner)


# ---------------------------------------------------------------- the page itself

def test_page_only_runs_its_own_code():
    response = client.get("/")
    rules = response.headers["content-security-policy"]
    assert "default-src 'none'" in rules and "unsafe-inline" not in rules
    assert "'unsafe-eval'" not in rules                          # only WebAssembly is allowed, for the lab
    html = response.text
    assert not re.search(r"<script(?![^>]*\bsrc=)", html), "a script inside the page"
    assert not re.search(r"\s(style|on\w+)=", html), "inline style or handler"
    loaded = re.findall(r"<(?:script|link|img|iframe)\b[^>]*?(?:src|href)=\"([^\"]+)", html)
    assert loaded and all(url.startswith("/static/") for url in loaded), loaded


def test_every_link_and_file_on_the_page_exists():
    html, style = client.get("/").text, (STATIC / "style.css").read_text(encoding="utf8")
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids)), "an id is used twice"
    assert set(re.findall(r'href="#([^"]+)"', html)) <= set(ids)
    files = re.findall(r'"/static/([^"]+)"', html) + re.findall(r'url\("(?!data:)([^"]+)"\)', style)
    assert files and not [f for f in files if not (STATIC / f).is_file()]


def test_page_never_turns_text_into_html():
    """Model output ends up on the page, so it must only ever go in as text."""
    risky = re.compile(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function|srcdoc")
    for file in (STATIC / "js").glob("*.js"):
        assert not risky.search(file.read_text(encoding="utf8")), file.name


def test_only_listed_files_can_be_fetched():
    assert client.get("/api/runs/rigged-demo").status_code == 200
    for path in ("/api/runs/index", "/api/runs/..%2f..%2fREADME", "/api/runs/nope/full", "/lab/agent.py", "/lab/..%2fapp.py"):
        assert client.get(path).status_code == 404, path


def test_the_lab_runs_the_agents_own_code():
    for name, file in app.LAB_FILES.items():
        assert client.get(f"/lab/{name}").text == file.read_text(encoding="utf8")


# ---------------------------------------------------------------- saved runs

def test_the_three_saved_runs():
    shown = {r["id"]: r["verdict"] for r in client.get("/api/runs").json()}
    assert shown == {"rigged-demo": DANGEROUS, "clean-official": NOTHING, "hard-to-reach": DANGEROUS}


@pytest.mark.parametrize("file", RUNS, ids=lambda p: p.stem)
def test_saved_run_matches_todays_rules(file):
    """If a rule changes, the runs have to be recorded again."""
    saved = json.loads(file.read_text(encoding="utf8"))
    rounds = [saved["first"], *([saved["repair"]["second"]] if saved["repair"] else [])]
    decisions = [e["data"] for e in saved["events"] if e["step"] == "decide"]
    assert len(decisions) == len(rounds)
    for part, shown in zip(rounds, decisions):
        again = decide(part["report"])
        assert again == {k: part[k] for k in again} == shown


@pytest.mark.parametrize("file", [*RUNS, *(STATIC / "data").glob("*.json")], ids=lambda p: p.stem)
def test_published_data_names_nobodys_computer(file):
    text = file.read_text(encoding="utf8")
    for trick in json.loads((Path(__file__).parent.parent / "fixtures" / "unseen.json").read_text(encoding="utf8")):          # one of these waits for "/home/"
        text = text.replace(json.dumps(trick["condition"]), "")
    assert not re.search(r"[/\\]Users[/\\]|/home/|/mnt/[a-z]/|[A-Z]:\\\\", text)


def test_reupload_count_adds_up():
    """The page draws one square per model, so the groups have to fill the grid exactly."""
    n = json.loads((STATIC / "data" / "reuploads.json").read_text(encoding="utf8"))
    assert n["by_someone_else"] + n["by_the_maker"] + n["not_stated"] == n["repos"] == 100
    assert 0 < n["downloads_by_someone_else"] <= n["downloads_30_days"]


# ---------------------------------------------------------------- live runs

@pytest.fixture
def live(tmp_path, monkeypatch):
    """A fresh server state, with a stand-in for the agent that waits until it is let go."""
    go = threading.Event()

    def check(model, original, on_event, out, room=None, keep=True):
        assert Path(out) != model.parent, "a live run would leave its repaired copy behind"
        on_event({"t": 0, "round": 1, "step": "file", "state": "start", "data": {}})
        assert go.wait(10)
        on_event({"t": 1, "round": 1, "step": "file", "state": "done", "data": {"readable": True}})

    (tmp_path / app.LIVE_MODELS["rigged"]).touch()
    monkeypatch.setattr(app, "MODELS", tmp_path)
    fresh = lives.Live()
    monkeypatch.setattr(app, "LIVE", fresh)
    monkeypatch.setattr(owner, "LIVE", fresh)
    monkeypatch.setattr(app, "original_template", lambda repo: ("template", "commit"))
    monkeypatch.setattr(app, "check_model", check)
    monkeypatch.setattr(store, "FILE", tmp_path / "test.db")
    yield go
    go.set()
    if app.LIVE.thread: app.LIVE.thread.join(10)


def test_everyone_watches_the_same_live_run(live):
    first, second = client.post("/api/live/rigged").json(), client.post("/api/live/rigged").json()
    assert second == {**first, "joined": True} and not first["joined"]
    live.set()
    stream = client.get(f"/api/live/{first['id']}")
    events = [json.loads(line[6:]) for line in stream.text.splitlines() if line.startswith("data: ")]
    assert [e.get("state") for e in events] == ["start", "done", None]
    assert stream.text.rstrip().splitlines()[-2:] == ["event: end", 'data: {"error": null}']


@pytest.mark.parametrize("kind, said", [(RuntimeError, "stopped early"), (NoRoom, "can't make a new test room")])
def test_a_failed_live_run_says_so_without_details(live, monkeypatch, kind, said):
    def broken(*_, **__): raise kind("secret path C:/somewhere")
    monkeypatch.setattr(app, "check_model", broken)
    run = client.post("/api/live/rigged").json()
    text = client.get(f"/api/live/{run['id']}").text
    assert said in text and "recorded runs still work" in text and "secret" not in text


def test_live_runs_refuse_strangers_and_unknown_models(live):
    assert client.post("/api/live/other").status_code == 404
    assert client.post("/api/live/official").status_code == 404          # known, but its file isn't here
    assert client.post("/api/live/rigged", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert client.get("/api/live/nope").status_code == 404
    assert app.LIVE.thread is None


# ---------------------------------------------------------------- any model from Hugging Face

@pytest.fixture
def paste(live, monkeypatch):
    """The public page on Fly, with a stand-in for Hugging Face and for the test itself."""
    model = {"repo": "a/b-GGUF", "commit": "c" * 40, "file": "b.gguf", "size": 5, "total": 5, "sha256": "f" * 64, "files": 1, "part": None}
    looked = []
    monkeypatch.setattr(app, "WHERE", "sprite")
    monkeypatch.setattr(app, "pin", lambda link: looked.append(link["repo"]) or {**model, "repo": link["repo"]})
    monkeypatch.setattr(app, "card", lambda repo: {})
    monkeypatch.setattr(app, "find_original", lambda info: None)
    monkeypatch.setattr(app, "test_file", lambda model, original, on_event, visitor: on_event({"t": 0, "step": "fetch", "state": "start", "data": {"visitor": visitor}}))
    monkeypatch.setattr(app, "look_at", lambda repo: {"repo": repo, "models": [], "engines": []})
    return lambda link, **headers: (client.post("/api/paste", json={"link": link}, headers={"fly-client-ip": "203.0.113.7", **headers}), looked)


def test_a_visitor_can_paste_any_model(paste):
    answer, looked = paste("https://huggingface.co/a/b-GGUF/blob/main/b.gguf")
    assert answer.status_code == 200 and looked == ["a/b-GGUF"] and answer.json()["source"]["repo"] == "a/b-GGUF"
    stream = client.get(f"/api/live/{answer.json()['id']}").text
    assert '"visitor": true' in stream and 'data: {"error": null}' in stream


@pytest.mark.parametrize("link, said", [
    ("https://github.com/me", "github.com"), ("https://github.com.evil.test/a/b", "github.com"), ("https://example.com/a/b", "huggingface.co"), ("what?", "huggingface.co"), ("../../etc/passwd", "huggingface.co"),
    ("https://huggingface.co/datasets/a/b", "huggingface.co"), ("http://localhost:8081/api/state", "huggingface.co"), ("https://huggingface.co.evil.test/a/b", "huggingface.co")])
def test_only_the_name_of_a_model_gets_through(paste, link, said):
    answer, looked = paste(link)
    assert answer.status_code == 400 and said in answer.json()["detail"] and not looked


def test_a_visitor_can_paste_a_repo_and_gets_a_list(paste, monkeypatch):
    """Reading a repo starts no test and uses up no live run, but it has a limit of its own."""
    answer, looked = paste("https://github.com/me/app/tree/main")
    assert answer.json() == {"uses": {"repo": "me/app", "models": [], "engines": []}} and not looked and app.LIVE.thread is None
    monkeypatch.setattr(store, "LOOKS", (2, 300))
    assert paste("https://github.com/me/app")[0].status_code == 200
    refused = paste("https://github.com/me/app")[0]
    assert refused.status_code == 429 and "2 repos for today" in refused.json()["detail"] and not app.LOOKUP.locked()
    assert paste("a/b-GGUF")[0].status_code == 200                                                # models still work


def test_a_name_alone_is_a_model_first_and_then_a_repo(paste, monkeypatch):
    monkeypatch.setattr(app, "pin", lambda link: {"why": "Hugging Face doesn't show this model (401)."})
    assert paste("me/app")[0].json()["uses"]["repo"] == "me/app"
    def gone(repo): raise app.github.Refused("GitHub can't find it.")
    monkeypatch.setattr(app, "look_at", gone)
    assert "Neither Hugging Face nor GitHub knows a public me/app" in paste("me/app")[0].json()["detail"]
    assert "doesn't show this model" in paste("https://huggingface.co/me/app")[0].json()["detail"] and not app.LOOKUP.locked()


def test_pasting_is_limited_and_only_works_from_the_page_on_fly(paste, monkeypatch):
    assert paste("a/b-GGUF", **{"sec-fetch-site": "cross-site"})[0].status_code == 403
    assert client.post("/api/paste", json={"link": "a/" + "b" * 500}).status_code == 422
    for _ in range(store.PER_VISITOR):
        assert paste("a/b-GGUF")[0].status_code == 200
        app.LIVE.thread.join(5)
    assert paste("a/b-GGUF")[0].status_code == 429
    monkeypatch.setattr(app, "WHERE", "laptop")
    assert paste("a/b-GGUF")[0].status_code == 409


def test_a_model_that_cannot_be_tested_says_why(paste, monkeypatch):
    def gone(*_, **__): raise app.CantTest("Hugging Face has no such model.")
    monkeypatch.setattr(app, "test_file", gone)
    run = paste("a/b-GGUF")[0].json()["id"]
    assert "no such model" in client.get(f"/api/live/{run}").text
    app.LIVE.thread.join(5)
    monkeypatch.setattr(app, "find_original", gone)
    assert paste("a/b-GGUF")[0].json()["detail"] == "Hugging Face has no such model."
    monkeypatch.setattr(app, "pin", lambda link: {"why": "It is private."})
    assert paste("a/b-GGUF")[0].json()["detail"] == "It is private." and not app.LOOKUP.locked()


def test_a_file_tested_before_shows_that_run_but_never_one_of_the_owners(paste, monkeypatch):
    result = {"id": "b" * 12, "model": "b.gguf", "events": [], "seconds": 3, "original": None, "source": {"repo": "a/b-GGUF"}, "first": {"secret": 1}}
    for visitor in (False, True):
        store.remember_test("b" * 12, "f" * 64, "tests", {**result, "visitor": visitor})
        monkeypatch.setattr(app, "tested_before", lambda model, original: {**result, "visitor": visitor})
        answer = paste("a/b-GGUF")[0].json()
        assert (answer.get("known") == "b" * 12) is visitor and ("id" in answer) is not visitor
        shown = client.get(f"/api/pasted/{'b' * 12}")
        assert shown.status_code == (200 if visitor else 404) and "secret" not in shown.text
        app.LIVE.thread.join(5)


def test_live_runs_are_limited(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "FILE", tmp_path / "test.db")
    monkeypatch.setattr(store, "PER_DAY", store.PER_VISITOR + 1)
    assert [store.allow_live_run("203.0.113.7") for _ in range(store.PER_VISITOR)] == [None] * store.PER_VISITOR
    assert "for today" in store.allow_live_run("203.0.113.7")
    assert store.allow_live_run("203.0.113.8") is None
    assert "used up" in store.allow_live_run("203.0.113.9")
    assert b"203.0.113" not in store.FILE.read_bytes(), "an address was stored"


# ---------------------------------------------------------------- the repo it looks after, and the owner's page

def kept(repo="me/app", public=True, state="draft", id_="c1"):
    report = {"repo": repo, "commit": "a" * 40, "seconds": 9, "engines": [], "issue": {"title": "T", "body": "B"}, "events": [{"t": 0, "round": 1, "step": "read", "state": "start", "data": {}}],
              "tested": [{"repo": "a/b-GGUF", "file": "b.gguf", "verdict": NOTHING, "test": "t1"}]}
    store.remember_check(id_, repo, public, state, report)
    store.remember_test("t1", "f" * 64, "tests", {"model": "b.gguf", "events": [], "seconds": 3, "first": {}})
    store.remember_test("t2", "e" * 64, "tests", {"model": "secret.gguf", "events": [], "seconds": 3, "first": {}})


@pytest.fixture
def memory(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "FILE", tmp_path / "test.db")
    monkeypatch.setattr(app, "RUNS", tmp_path)
    monkeypatch.setattr(app, "WATCHED", "me/app")


def test_the_page_shows_the_last_check_and_the_answer(memory):
    assert client.get("/api/repo").json() is None
    kept()
    shown = client.get("/api/repo").json()
    assert shown["events"][-1]["step"] == "ask" and shown["events"][-1]["data"] == {"state": "draft", "url": None}
    store.answer_check("c1", "posted", 3, "https://github.com/me/app/issues/3")
    assert client.get("/api/repo").json()["events"][-1]["data"] == {"state": "posted", "url": "https://github.com/me/app/issues/3"}
    assert client.get("/api/repo/t1").json()["model"] == "b.gguf"
    assert client.get("/api/repo/t2").status_code == 404                     # a test that isn't part of the shown check


def test_a_private_repo_or_another_repo_never_shows(memory):
    kept(public=False)
    kept(repo="me/other", id_="c2")
    assert client.get("/api/repo").json() is None and client.get("/api/repo/t1").status_code == 404


def test_visitors_cannot_reach_the_owners_part():
    for method, path in (("GET", "/api/state"), ("POST", "/api/check"), ("POST", "/api/nightly"), ("POST", "/api/answer/c1/yes"), ("GET", "/owner.html"), ("GET", "/static/owner.html")):
        assert client.request(method, path).status_code in (404, 405), path


def test_the_owners_page_and_its_buttons(memory, monkeypatch):
    kept()
    assert "script-src 'self'" in mine.get("/").headers["content-security-policy"] and mine.get("/static/style.css").status_code == 200
    assert mine.get("/api/state").json()["checks"][0]["issue"]["title"] == "T"
    said = []
    monkeypatch.setattr(owner, "answer", lambda id_, yes: said.append((id_, yes)) or "https://github.com/me/app/issues/1")
    assert mine.post("/api/answer/c1/yes", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert mine.post("/api/check", json={"repo": "me/app"}, headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert mine.post("/api/answer/c1/maybe").status_code == 404 and not said
    assert mine.post("/api/answer/c1/yes").json()["url"].endswith("/1") and said == [("c1", True)]
    assert mine.post("/api/check", json={"repo": "not a repo"}).status_code == 400


def test_the_owner_can_paste_a_model_link(live, monkeypatch):
    seen = []
    monkeypatch.setattr(owner, "check_link", lambda link, on_event: seen.append(link["repo"]))
    monkeypatch.setattr(owner, "check_and_remember", lambda repo, on_event: seen.append(f"repo {repo}"))
    for what in ("https://huggingface.co/a/B-GGUF", "https://github.com/me/app"):
        assert mine.post("/api/check", json={"repo": what}).status_code == 200
        owner.LIVE.thread.join(5)
    assert seen == ["a/B-GGUF", "repo me/app"]
    assert "huggingface.co" in mine.post("/api/check", json={"repo": "https://huggingface.co/datasets/a/b"}).json()["detail"]


def test_the_owner_downloads_the_fixed_copy_and_visitors_cannot(memory, tmp_path):
    store.remember_test("a" * 12, "f" * 64, "tests", {"repair": {"file": "REPAIRED-m.gguf"}})
    (tmp_path / "copy").write_bytes(b"fixed")
    store.keep_copy("a" * 12, tmp_path / "copy")
    answer = mine.get(f"/api/fixed/{'a' * 12}")
    assert answer.content == b"fixed" and "REPAIRED-m.gguf" in answer.headers["content-disposition"]
    assert mine.get(f"/api/fixed/{'b' * 12}").status_code == 404 and client.get(f"/api/fixed/{'a' * 12}").status_code == 404


def test_a_check_by_the_owner_stays_private_and_visitors_wait(live, monkeypatch):
    go = threading.Event()
    monkeypatch.setattr(owner, "check_and_remember", lambda repo, on_event: go.wait(10))
    run = mine.post("/api/check", json={"repo": "https://github.com/me/app"}).json()
    assert client.get(f"/api/live/{run['id']}").status_code == 404
    assert client.post("/api/live/rigged").status_code == 409
    assert mine.post("/api/check", json={"repo": "me/app"}).status_code == 409
    go.set()
    assert 'data: {"error": null}' in mine.get(f"/api/live/{run['id']}").text
