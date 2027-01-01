"""The owner's page: check a repo or one model now, read the draft issue, say yes or no.

On Fly this is a service of its own with a private address. Fly asks for a sign-in before anything
reaches this code. On a laptop it only listens on this computer.
"""
import os
import re
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse

import github
import store
from huggingface import CantTest
from live import LIVE
from watch import answer, check_and_remember, check_link, pasted_model

HERE = Path(__file__).resolve().parent
WATCHED = os.environ.get("MOUSETRAP_REPO", "")             # owner/repo, set by deploy/up.py
owner = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def in_words(error):
    """What went wrong, for the owner. Our own messages are safe to show, others stay in the log."""
    return str(error) if isinstance(error, (github.Refused, CantTest, RuntimeError)) else "The check stopped early. The log says why."


def only_from_this_page(request):
    """A browser says which site a request comes from. Another site must not be able to press our buttons."""
    if request.headers.get("sec-fetch-site", "same-origin") != "same-origin": raise HTTPException(403, "press it on the page")


@owner.get("/")
def page(): return FileResponse(HERE / "owner.html")


@owner.get("/api/state")
def state():
    seen = [{**{k: c[k] for k in ("id", "repo", "at", "state", "url")}, "issue": c["report"]["issue"], "paper": c["report"].get("paper"), "seconds": c["report"]["seconds"],
             "commit": c["report"]["commit"], "tested": [{**{k: m.get(k) for k in ("repo", "file", "verdict", "why", "test")}, "copy": store.fixed_copy(m.get("test")) is not None}
                                                                 for m in c["report"]["tested"]],
             "engines": [{"engine": e["engine"], "version": e["version"], "problems": len(e["problems"])} for e in c["report"]["engines"]]}
            for c in store.checks(limit=10)]
    return {"repo": WATCHED, "connector": github.connector() is not None, "running": LIVE.id if LIVE.running() else None,
            "busy": LIVE.name if LIVE.running() else None, "checks": seen}


def start(name, job):
    with LIVE.lock:
        if LIVE.running(): raise HTTPException(409, "The agent is busy with another job. Try again in a few minutes.")
        return LIVE.start(f"check of {name}", job, in_words)


@owner.post("/api/check")
async def check(request: Request):
    """A GitHub repo, or a link to one model on Hugging Face."""
    only_from_this_page(request)
    what = str((await request.json()).get("repo", "")).strip()
    if model := pasted_model(what): return {"id": start(model["repo"], lambda on_event: check_link(model, on_event))}
    repo = re.sub(r"^(https?://)?(www\.)?github\.com/|\.git$", "", "/".join(what.split("/")[:5]) if "github.com" in what else what).strip("/")
    if "github.com" in what: repo = "/".join(repo.split("/")[:2])                # a link to a file or a branch still names its repo
    if not github.REPO.fullmatch(repo): raise HTTPException(400, "Expected a GitHub repo like owner/repo, or a link to a model on huggingface.co.")
    return {"id": start(repo, lambda on_event: check_and_remember(repo, on_event))}


@owner.post("/api/nightly")
def nightly(request: Request):
    """What the nightly automation calls. It answers when the check is over, so the Sprite stays awake until then."""
    only_from_this_page(request)
    if not WATCHED: raise HTTPException(400, "there is no repo to look after")
    start(WATCHED, lambda on_event: check_and_remember(WATCHED, on_event))
    LIVE.thread.join(1500)
    return {"error": LIVE.error}


@owner.get("/api/live/{run_id}")
async def watch(run_id: str): return LIVE.watch(run_id)


@owner.get("/api/fixed/{test_id}")
def fixed(test_id: str):
    """The fixed copy of one model, to use instead of the one that was tested."""
    file = store.fixed_copy(test_id)
    if not file: raise HTTPException(404, "That copy isn't kept any more. Check the repo again to get a new one.")
    return FileResponse(file, filename=store.test_result(test_id)["repair"]["file"], media_type="application/octet-stream")


@owner.post("/api/answer/{check_id}/{word}")
def say(check_id: str, word: str, request: Request):
    """The owner's yes or no to a draft."""
    only_from_this_page(request)
    if word not in ("yes", "no"): raise HTTPException(404, "yes or no")
    try: return {"url": answer(check_id, word == "yes")}
    except github.Refused as e: raise HTTPException(409, str(e)) from None
