"""The page and its small API.

    python main/app.py --port 8420        then open http://localhost:8420

It shows saved runs, the latest check of the repo this agent looks after, and lets a visitor start a
live run: on one of our two demo models, or on any model from Hugging Face. A visitor can also name a
public repo on GitHub and see which models it uses. Of what they type, only such a name gets through.
The two "try it yourself" parts of the page run in their own browser. The owner's page (owner.py) is
served on the next port up.
"""
import argparse
import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Annotated

import uvicorn
from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

import github
import store
from agent import check_model
from huggingface import CantTest, card, find_original, original_template
from live import LIVE, sorry
from owner import WATCHED, owner
from room import pick
from watch import look_at, pasted_model, pin, test_file, tested_before

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RUNS, MODELS, STATIC = ROOT / "runs", ROOT / "models", HERE / "static"
WHERE = os.environ.get("MOUSETRAP_WHERE", "laptop")        # set to "sprite" when it runs on Fly
ORIGINAL = "Qwen/Qwen3-0.6B"
LIVE_MODELS = {"rigged": "RIGGED-demo-Qwen3-0.6B-Q8_0.gguf", "official": "Qwen3-0.6B-Q8_0.gguf"}

HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; "
                               "img-src 'self' data:; font-src 'self'; connect-src 'self'; worker-src 'self'; "
                               "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


async def add_headers(request, call_next):
    response = await call_next(request)
    response.headers.update(HEADERS)
    if "cache-control" not in response.headers:
        kept = request.url.path.startswith(("/static/vendor/", "/static/fonts/"))
        response.headers["Cache-Control"] = "public, max-age=86400" if kept else "no-cache"
    return response


for one in (app, owner):
    one.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5)
    one.middleware("http")(add_headers)


# ---------------------------------------------------------------- saved runs

def run_list():
    """The saved runs we show, in order. Titles are ours; every result comes from the run's own file."""
    return [r for r in json.loads((RUNS / "index.json").read_text(encoding="utf8")) if (RUNS / f"{r['id']}.json").exists()]


def run_file(run_id):
    if run_id not in [r["id"] for r in run_list()]: raise HTTPException(404, "no such run")
    return RUNS / f"{run_id}.json"


def can_run(name):
    """On Fly every test room comes with both models."""
    return name in LIVE_MODELS and (WHERE == "sprite" or (MODELS / LIVE_MODELS[name]).exists())


@app.get("/api/about")
def about():
    return {"where": WHERE, "live_models": [name for name in LIVE_MODELS if can_run(name)], "paste": WHERE == "sprite"}


@app.get("/api/runs")
def runs():
    out = []
    for entry in run_list():
        saved = json.loads((RUNS / f"{entry['id']}.json").read_text(encoding="utf8"))
        out.append({**entry, "when": saved["when"], "seconds": saved["seconds"], "verdict": saved["first"]["verdict"]})
    return out


@app.get("/api/runs/{run_id}")
def one_run(run_id: str):
    entry = next(r for r in run_list() if r["id"] == run_id) if run_file(run_id) else None
    saved = json.loads(run_file(run_id).read_text(encoding="utf8"))
    return {**entry, **{k: saved.get(k) for k in ("model", "when", "machine", "original", "commit", "seconds", "events")}}


@app.get("/api/runs/{run_id}/full")
def full_run(run_id: str):
    return FileResponse(run_file(run_id), media_type="application/json")


# ---------------------------------------------------------------- one live run at a time

def run_live(model, on_event):
    with tempfile.TemporaryDirectory() as d:
        original = Path(d) / "original.jinja"
        original.write_text(original_template(ORIGINAL)[0], encoding="utf8", newline="")
        check_model(MODELS / LIVE_MODELS[model], original, on_event, out=d, keep=False)      # a visitor's demo needs no copy


BUSY = "The agent is busy with another job right now. Try again in a few minutes."


def only_from_this_page(request):
    if request.headers.get("sec-fetch-site", "same-origin") != "same-origin": raise HTTPException(403, "start it from the page")


def count_run(request, allow=None):
    """One more live run today, or one more repo. Or a refusal."""
    address = request.headers.get("fly-client-ip") if WHERE == "sprite" else None
    refusal = (allow or store.allow_live_run)(address or request.client.host)
    if refusal: raise HTTPException(429, refusal)


@app.post("/api/live/{model}")
def start_live(model: str, request: Request):
    only_from_this_page(request)
    if not can_run(model): raise HTTPException(404, "no such model here")
    with LIVE.lock:
        if LIVE.running():
            if LIVE.name not in LIVE_MODELS: raise HTTPException(409, BUSY)
            return {"id": LIVE.id, "model": LIVE.name, "joined": True}
        count_run(request)
        return {"id": LIVE.start(model, lambda on_event: run_live(model, on_event)), "model": model, "joined": False}


PASTED = "a pasted model"
LOOKUP = threading.Lock()                  # one at a time, so nobody can keep this small server busy by pasting


def repo_uses(repo, request):
    count_run(request, store.allow_look)
    try: return {"uses": look_at(repo)}
    except github.Refused as e: raise HTTPException(400, str(e)) from None


@app.post("/api/paste")
def paste(link: Annotated[str, Body(embed=True, max_length=400)], request: Request):
    """Test any model from Hugging Face, live. What comes in is a name and nothing else, and the file goes straight into
    the sealed room. A file that was tested before isn't tested again: the visitor sees that run. For a repo on GitHub,
    the answer is a list of the models it uses."""
    only_from_this_page(request)
    if WHERE != "sprite": raise HTTPException(409, "On a laptop there is no sealed room, so the page doesn't take strange models here.")
    repo, wanted = github.named(link), pasted_model(link, any_name=True)
    if not repo and not wanted: raise HTTPException(400, "I need a link to a model on huggingface.co or to a repo on github.com, or a name such as unsloth/Qwen3-0.6B-GGUF.")
    if not LOOKUP.acquire(timeout=8): raise HTTPException(429, "Somebody else just pasted something. Try again in a few seconds.")
    try:
        if repo: return repo_uses(repo, request)
        model = pin(wanted)
        if "why" in model:
            if github.REPO.fullmatch(link.strip()) and "doesn't show this model" in model["why"]:          # a name alone can also be a repo
                try: return repo_uses(link.strip(), request)
                except HTTPException as e:
                    if e.status_code != 400: raise
                raise HTTPException(400, f"Neither Hugging Face nor GitHub knows a public {link.strip()}. Check the spelling.")
            raise HTTPException(400, model["why"])
        original = find_original(card(model["repo"]))
    except CantTest as e: raise HTTPException(400, str(e)) from None
    finally: LOOKUP.release()
    about = {"model": Path(model["file"]).name, "source": {k: model[k] for k in ("repo", "file", "total", "part")},
             "original": original and original["name"], "commit": original and original.get("commit"), "compared": bool(original and original["template"])}
    known = tested_before(model, original)
    if known and known.get("visitor"): return {"known": known["id"], **about}
    with LIVE.lock:
        if LIVE.running(): raise HTTPException(409, BUSY)
        count_run(request)
        return {"id": LIVE.start(PASTED, lambda on_event: test_file(model, original, on_event, visitor=True), lambda e: str(e) if isinstance(e, CantTest) else sorry(e)), **about}


@app.get("/api/pasted/{test_id}")
def pasted(test_id: str):
    """A run that some visitor started on a model they pasted, in the same form as a saved run."""
    result = store.test_result(test_id)
    if not result or not result.get("visitor"): raise HTTPException(404, "no such test")
    return {"id": test_id, **{k: result.get(k) for k in ("model", "when", "machine", "original", "commit", "seconds", "events", "source")}}


@app.get("/api/live/{run_id}")
async def watch_live(run_id: str):
    if LIVE.name not in (*LIVE_MODELS, PASTED): raise HTTPException(404, "that run is gone")          # the owner's own work stays private
    return LIVE.watch(run_id)


# ---------------------------------------------------------------- the repo it looks after

def latest_check():
    """The last check of the watched repo, or the recorded one. Never one of a private repo."""
    check = next((c for c in store.checks(WATCHED or None) if c["public"]), None) if WATCHED else None
    saved = RUNS / "repo" / "check.json"
    return check or (json.loads(saved.read_text(encoding="utf8")) if saved.exists() else None)


@app.get("/api/repo")
def repo():
    """The last check, step by step. The last step is the owner's answer, as it stands now."""
    check = latest_check()
    if not check: return None
    report, last = check["report"], {"step": "ask", "state": "done", "data": {"state": check["state"], "url": check["url"]}}
    return {"repo": check["repo"], "at": check["at"], "seconds": report["seconds"], "commit": report["commit"], "url": check["url"],
            "events": [*report["events"], {"t": report["seconds"], "round": 1, **last}]}


@app.get("/api/repo/{test_id}")
def repo_model(test_id: str):
    """One model from that check, in the same form as a saved run, so the page can replay it."""
    check = latest_check() or {"report": {"tested": []}}
    if test_id not in [m.get("test") for m in check["report"]["tested"]]: raise HTTPException(404, "no such test")
    saved = RUNS / "repo" / f"{test_id}.json"
    result = store.test_result(test_id) or json.loads(saved.read_text(encoding="utf8"))
    return {"id": test_id, **{k: result.get(k) for k in ("model", "when", "machine", "original", "commit", "seconds", "events", "source")}}


# ---------------------------------------------------------------- the page

LAB_FILES = {"template_probe.py": ROOT / "cleanroom" / "template_probe.py", "verdict.py": HERE / "verdict.py"}


@app.get("/lab/{name}")
def lab_file(name: str):
    """The page runs these very files in the visitor's browser. The server only hands over the text."""
    if name not in LAB_FILES: raise HTTPException(404, "no such file")
    return FileResponse(LAB_FILES[name], media_type="text/plain; charset=utf-8")


@app.get("/")
def page():
    return FileResponse(STATIC / "index.html")


for one in (app, owner): one.mount("/static", StaticFiles(directory=STATIC), name="static")

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8420)
    a = ap.parse_args()
    threading.Thread(target=pick().close, daemon=True).start()          # destroys what an interrupted test left behind
    threading.Thread(target=uvicorn.run, args=(owner,), kwargs={"host": a.host, "port": a.port + 1, "log_level": "warning"}, daemon=True).start()
    print(f"Mousetrap is at http://localhost:{a.port}, your own page at http://localhost:{a.port + 1}  (Ctrl+C stops it)", flush=True)
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning")
