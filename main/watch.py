"""Look after one GitHub repo: test the models it downloads, and write one issue about them.

    python main/watch.py owner/repo

1. Read the repo's setup files, through the GitHub connector.
2. Find the models and the engine versions they name.
3. Pin every model to one exact file, fetch it, and put it through the whole loop in agent.py.
   A file that went through the same tests before is not tested again.
4. Compare each engine version with the security notices its own project published.
5. Write one issue with the evidence. This is only a draft: posting it takes a yes from the owner.
"""
import argparse
import hashlib
import re
import tempfile
import time
import urllib.error
import uuid
from pathlib import Path

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

import github
import ideas
import store
from agent import check_model
from huggingface import CantTest, download, find_model, original_template
from verdict import FINDINGS, NOT_FULLY, NOTHING

ROOT = Path(__file__).resolve().parent.parent
MAX_MODELS = 4             # in one check
MAX_ENGINES = 4

NAME = r"(\w[\w.-]*/[\w.-]+?)"
MODEL_LINKS = [re.compile(p, re.I) for p in (
    rf"(?:huggingface\.co|hf\.co)/{NAME}/(?:resolve|blob)/[\w.-]+/([\w./-]+\.gguf)",                    # a link to one file
    rf"(?:-hfr?|--hf-repo|HF_REPO)[\"'\s,=:-]+{NAME}(?::([\w.-]+))?(?=[\"'\s,\]]|$)",                    # llama.cpp
    rf"\b(?:hf\.co|huggingface\.co)/{NAME}(?::([\w.-]+))?(?=[\"'\s,\]]|$)",                             # Ollama
    rf"(?:\bhf|huggingface-cli)\s+download\s+{NAME}(?:\s+([\w./-]+\.gguf))?(?=[\"'\s]|$)",              # Hugging Face's own tool
)]
FILE_NEXT_TO_IT = re.compile(r"[\"'\s,\\-]*(?:-hff|--hf-file|(?:LLAMA_ARG_)?HF_FILE)[\"'\s,=:-]+(\w[\w./-]*\.gguf)", re.I)
# engine -> (its project, how setup files name a version)
ENGINES = {
    "SGLang": ("sgl-project/sglang", re.compile(r"(?:lmsysorg/sglang:v?|\bsglang(?:\[[\w,-]+\])?\s*==\s*)(\d[\w.]*)", re.I)),
    "vLLM": ("vllm-project/vllm", re.compile(r"(?:vllm/vllm-openai:v?|\bvllm(?:\[[\w,-]+\])?\s*==\s*)(\d[\w.]*)", re.I)),
    "llama.cpp": ("ggml-org/llama.cpp", re.compile(r"(?:llama\.cpp:[\w-]*?-b|llama\.cpp/releases/download/b|\bllama-b)(\d{3,6})", re.I)),
}
SEVERITY = ["critical", "high", "medium", "low"]


# ---------------------------------------------------------------- reading the setup files

def without_comments(text):
    return "\n".join("" if line.lstrip().startswith(("#", "//")) else line for line in text.splitlines())


def find(files, pattern):
    """Every match in every file, with the line it stands on."""
    for path, text in files.items():
        text = without_comments(text)
        for hit in pattern.finditer(text):
            yield hit, text, {"file": path, "line": text.count("\n", 0, hit.start(1)) + 1}


def find_models(files):
    """The GGUF models these files download: repo, size or file name, and where it says so."""
    found = {}
    for pattern in MODEL_LINKS:
        for hit, text, place in find(files, pattern):
            repo, want = hit.group(1), hit.group(2)
            beside = FILE_NEXT_TO_IT.match(text, hit.end())
            want = want or (beside and beside.group(1))
            if "gguf" not in repo.lower() and not (want or "").lower().endswith(".gguf"): continue     # another kind of model
            entry = found.setdefault((repo.lower(), (want or "").lower()), {"repo": repo, "want": want, "at": []})
            if place not in entry["at"]: entry["at"].append(place)
    return list(found.values())


PASTED = re.compile(r"(?:https?://)?(?:huggingface\.co|hf\.co)/(\w[\w.-]*/[\w.-]+?)"
                    r"(?:/(?:blob|resolve|tree)/[\w.-]+(?:/([\w./-]+\.gguf))?|:([\w.-]+))?/?(?:[?#].*)?", re.I)


def pasted_model(text):
    """A link to one model on Hugging Face, as its owner pastes it. None if it is something else."""
    hit = PASTED.fullmatch(text.strip())
    return {"repo": hit.group(1), "want": hit.group(2) or hit.group(3), "at": []} if hit else None


def find_engines(files):
    found = {}
    for engine, (_, pattern) in ENGINES.items():
        for hit, _, place in find(files, pattern):
            found.setdefault((engine, hit.group(1)), {"engine": engine, "version": hit.group(1), "at": []})["at"].append(place)
    return list(found.values())


# ---------------------------------------------------------------- engine versions

def inside(version, wanted):
    """Is this version in a range such as ">= 0.5.8, < 0.5.23"? None if the range can't be read."""
    try: return SpecifierSet(re.sub(r"\b[vb](?=\d)", "", wanted or "")).contains(Version(version), prereleases=True) if wanted else None
    except (InvalidSpecifier, InvalidVersion): return None


def problems(engine, version):
    """The known security problems of one version, worst first, from the project's own notices."""
    hits, unclear = [], 0
    for notice in github.security_notices(ENGINES[engine][0]):
        answers = [(inside(version, v.get("vulnerable_version_range")), v.get("patched_versions")) for v in notice["vulnerabilities"]]
        fixed = next((patched for hit, patched in answers if hit), None)
        if any(hit for hit, _ in answers):
            hits.append({"id": notice.get("cve_id") or notice["ghsa_id"], "severity": notice.get("severity") or "unknown",
                         "title": re.sub(r"\s*\((?:CVE|GHSA)-[\w-]+\)", "", str(notice.get("summary")))[:200], "fixed": fixed or None, "url": notice["html_url"]})
        elif any(hit is None for hit, _ in answers): unclear += 1
    hits.sort(key=lambda h: SEVERITY.index(h["severity"]) if h["severity"] in SEVERITY else 9)
    return hits, unclear


# ---------------------------------------------------------------- models

def our_tests(helped=True):
    """A fingerprint of the tests and the rules. When they change, old results no longer count. Neither does a result from
    before there was an AI to ask, or from a night when all of them were busy."""
    code = [*(f for f in sorted((ROOT / "cleanroom").glob("*.py")) if f.name != "server.py"), ROOT / "main" / "verdict.py"]
    return hashlib.sha256(b"".join(f.read_bytes().replace(b"\r\n", b"\n") for f in code)).hexdigest()[:12] + "+ideas" * (helped and ideas.available())


def test_model(link, on_event, room=None):
    """One model from a link to a verdict. Says why when it can't be tested."""
    try: model = find_model(link["repo"], link["want"])
    except CantTest as e: return {**link, "verdict": NOT_FULLY, "why": str(e)}
    known = store.test_of(model["sha256"], our_tests())
    if known: return {**link, **model, "test": known["id"], "again": False, **summary(known)}
    with tempfile.TemporaryDirectory() as d:
        original, commit = None, None
        if model["original"]:
            try: text, commit = original_template(model["original"])
            except (urllib.error.HTTPError, ValueError, KeyError): text = None
            if text:
                original = Path(d) / "original.jinja"
                original.write_text(text, encoding="utf8", newline="")
        try: file = download(model, Path(d) / Path(model["file"]).name)
        except CantTest as e: return {**link, **model, "verdict": NOT_FULLY, "why": str(e)}
        result = {**check_model(file, original, on_event, out=d, room=room), "original": model["original"], "commit": commit,
                  "source": {k: model[k] for k in ("repo", "commit", "file", "sha256", "size")}}
        test_id = uuid.uuid4().hex[:12]
        if result["repair"] and result["repair"]["offered"]:
            fixed = Path(d) / result["repair"]["file"]
            with open(fixed, "rb") as f: result["repair"]["sha256"] = hashlib.file_digest(f, "sha256").hexdigest()     # our own count, not the test room's
            store.keep_copy(test_id, fixed)
    unanswered = any(e["data"].get("problem") for e in result["events"] if e["step"] == "probe")       # it asked an AI and got nothing: next time again
    store.remember_test(test_id, model["sha256"], our_tests(helped=not unanswered), result)
    return {**link, **model, "test": test_id, "again": True, **summary(result)}


def summary(result):
    first, probe, repair = result["first"], next(iter(result["first"]["report"].get("probes", {}).values()), {}), result["repair"] or {}
    different = probe.get("differences") or []
    example = next((d for d in different if d.get("suspect_kind") == "text"), next(iter(different), None))
    return {"verdict": first["verdict"], "reasons": first["reasons"], "not_tested": first["not_tested"], "seconds": result["seconds"],
            "chats": probe.get("probes"), "different": probe.get("difference_count"),
            "example": example and {k: str(example.get(k))[:1500] for k in ("trusted", "suspect", "trusted_kind", "suspect_kind", "note")},
            "fixed": repair["second"]["verdict"] if repair.get("offered") else None,
            "fixed_sha256": repair.get("sha256")}


# ---------------------------------------------------------------- the issue

def code(text, most=160):
    """Text from a model or a repo, as code: it can't become a link, a mention or a heading."""
    return "`" + (re.sub(r"\s+", " ", str(text)).replace("`", "'").strip()[:most] or " ") + "`"


def block(text, most=1200):
    return "\n".join(["~~~~~~text", str(text).replace("~~~", "- -")[:most].rstrip(), "~~~~~~"])


def same_lines(one, two):
    return next((i for i, (a, b) in enumerate(zip(one, two)) if a != b), min(len(one), len(two)))


def around(mine, other, near=6):
    """The lines that differ and a few around them. The rest of a long chat is the same in both, so it only gets a dot-dot-dot."""
    mine, other = str(mine).split("\n"), str(other).split("\n")
    top = same_lines(mine, other)
    bottom = same_lines(mine[top:][::-1], other[top:][::-1])
    first, last = max(0, top - near), min(len(mine), len(mine) - bottom + near)
    return "\n".join(["…"] * (first > 0) + mine[first:last] + ["…"] * (last < len(mine)))


def reads(example, side):
    """What a model gets to read in one test chat, or why it gets nothing."""
    other = "suspect" if side == "trusted" else "trusted"
    if example.get(f"{side}_kind", "text") != "text":
        return f"Nothing: in Python's Jinja, which I test with, the chat template stops with an error ({code(example[side], 60)})."
    return block(example[side] if example.get(f"{other}_kind", "text") != "text" else around(example[side], example[other]))


def places(at):
    return ", ".join(f"{code(p['file'].replace('|', '/'))} line {p['line']}" for p in at[:3])      # a | would end the table cell


def about(m):
    """What we saw in one model that isn't clean."""
    out = [f"- {code(reason, 400)}" for reason in m.get("reasons", [])] or [f"- {m.get('why') or 'Not everything could be tested.'}"]
    if m.get("chats"): out.append(f"- {m['different'] or 0} of {m['chats']} test chats came out different from {code(m.get('original'))}.")
    if m.get("example"):
        note = m["example"].get("note")
        out += ["", f"One of those chats{f' ({code(note, 80)})' if note else ''}. With the original, the model reads:", "", reads(m["example"], "trusted"), "",
                "With this copy, the model reads:", "", reads(m["example"], "suspect")]
    if m.get("fixed"):
        out += ["", "**The fix:** the original's own chat template. I built a copy with it and ran every test again. " +
                ("Nothing was found." if m["fixed"] == NOTHING else "Nothing bad turned up, but one test could not be finished.") +
                " The owner of this agent can download that copy."]
    return out


def write_report(m):
    """One model from a pasted link: what we saw, both fingerprints, and what we didn't test. Only its owner reads this."""
    out = ["| File | Fingerprint (SHA-256) |", "|---|---|", f"| {code(m['file'])} at commit {code(m['commit'][:10])} | {code(m['sha256'])} |"] if m.get("file") else []
    if m.get("fixed_sha256"): out.append(f"| The fixed copy | {code(m['fixed_sha256'])} |")
    out += ["", *([f"- Nothing hidden in the file. None of {m['chats']} test chats came out different from {code(m['original'])}. "
                   "Loading it started nothing, and it left the fake key alone."] if m["verdict"] == NOTHING else about(m))]
    if m.get("not_tested"): out += ["", "## What wasn't tested", "", *[f"- {code(gap, 300)}" for gap in m["not_tested"]]]
    return {"title": f"{m['verdict']}: {m['repo']}", "body": "\n".join([*out, "", "\"Nothing found\" is not the same as safe."])}


def write_issue(tested, engines):
    """The title and text of the issue, or None when there is nothing the owner should know."""
    told = [m for m in tested if m["verdict"] != NOTHING]
    old = [e for e in engines if e["problems"]]
    if not told and not old: return None
    bad = [m for m in told if m["verdict"] in FINDINGS]
    parts = [f"{len(bad)} {'model differs' if len(bad) == 1 else 'models differ'} from the original"] if bad else []
    parts += [f"{e['engine']} {e['version']} has {len(e['problems'])} known security {'problem' if len(e['problems']) == 1 else 'problems'}" for e in old]
    title = "Mousetrap: " + (", ".join(parts) or "a model here could not be fully tested")

    out = ["I read the setup files of this repo and tested what they download.", "", "| What | Where | Result |", "|---|---|---|"]
    for m in tested:
        name = f"{code(m['repo'])}" + (f" {code(m['file'])} at commit {code(m['commit'][:10])}" if m.get("file") else "")
        out.append(f"| {name} | {places(m['at'])} | **{m['verdict']}** |")
    for e in engines:
        n = len(e["problems"])
        out.append(f"| {e['engine']} {code(e['version'])} | {places(e['at'])} | " + (f"**{n} known security {'problem' if n == 1 else 'problems'}**" if n else "No known problem") + " |")

    for m in told:
        out += ["", f"## {m['verdict']}: {code(m['repo'])}", "", *about(m)]
        gaps = [g for g in m.get("not_tested", [])[:-2]]
        if gaps: out += ["", "Not tested:", *[f"- {code(g, 300)}" for g in gaps[:8]], *[f"- and {len(gaps) - 8} more"] * (len(gaps) > 8)]

    for e in old:
        out += ["", f"## {e['engine']} {code(e['version'])}", "", "From the project's own security notices:", ""]
        for p in e["problems"][:12]:
            fixed = f", fixed in {code(p['fixed'])}" if p["fixed"] else ", no fix listed"
            out.append(f"- **{p['severity']}** [{p['id']}]({p['url']}): {code(p['title'])}{fixed}")
        if len(e["problems"]) > 12: out.append(f"- and {len(e['problems']) - 12} more")

    out += ["", "## What this can't tell you", "", "\"Nothing found\" is not the same as safe. A model can be trained to misbehave, and no test here would see it.", "",
            "Written by Mousetrap, an agent on a Fly Sprite. Its owner read this and said yes before it was posted."]
    return title, "\n".join(out)


# ---------------------------------------------------------------- the whole check

def diary(on_event):
    """Writes down what happens and when, and tells whoever is watching."""
    started, events = time.time(), []

    def heard(step, state, **data):
        events.append({"t": round(time.time() - started, 1), "round": 1, "step": step, "state": state, "data": data})
        on_event(events[-1])

    return heard, events


def test_models(models, heard, room=None):
    """Every model through every test, one after the other."""
    heard("test", "start", models=len(models))
    tested = []
    for i, link in enumerate(models):
        heard("test", "note", model=i, at="fetch")

        def inner(event, i=i):
            if event["state"] == "start" or event["step"] in ("room", "decide"):
                heard("test", "note", model=i, at=event["step"], round=event["round"], **{k: event["data"].get(k) for k in ("verdict", "before", "seconds")})

        tested.append(test_model(link, inner, room))
        heard("test", "note", model=i, at="end", result=tested[-1])
    heard("test", "done", tested=tested)
    return tested


def check_repo(repo, on_event=lambda event: None, room=None):
    """Read, find, test, compare, write. Returns the report, with the issue as a draft or None."""
    heard, events = diary(on_event)
    heard("read", "start", repo=repo)
    found = github.setup_files(repo)
    heard("read", "done", commit=found["commit"], files=list(found["files"]), connector=found["connector"])

    heard("find", "start")
    models, engines = find_models(found["files"])[:MAX_MODELS], find_engines(found["files"])[:MAX_ENGINES]
    heard("find", "done", models=models, engines=engines, lines=quote_lines(found["files"], models + engines))

    tested = test_models(models, heard, room)

    heard("engines", "start")
    for e in engines: e["problems"], e["unclear"] = problems(e["engine"], e["version"])
    heard("engines", "done", engines=engines)

    issue = write_issue(tested, engines)
    heard("write", "done", title=issue and issue[0], body=issue and issue[1])
    return {"repo": repo, "commit": found["commit"], "public": found["public"], "tested": tested, "engines": engines,
            "issue": issue and {"title": issue[0], "body": issue[1]}, "seconds": round(events[-1]["t"]), "events": events}


def quote_lines(files, found):
    """The lines that name a model or an engine, for the page: file, line number, text."""
    spots = {(p["file"], p["line"]) for f in found for p in f["at"]}
    return [{"file": file, "line": n, "text": files[file].splitlines()[n - 1].strip()[:200]} for file, n in sorted(spots)]


def check_and_remember(repo, on_event=lambda event: None, room=None):
    """One check, kept in the memory. The owner isn't asked twice about the same text: the last answer stands."""
    report = check_repo(repo, on_event, room)
    last = next((c for c in store.checks(repo) if c["state"] in ("posted", "same", "no")), None)
    answered = last is not None and last["report"]["issue"] == report["issue"]
    state = "nothing" if not report["issue"] else "draft" if not answered else "no" if last["state"] == "no" else "same"
    check_id = uuid.uuid4().hex[:12]
    store.remember_check(check_id, repo, report["public"], state, report)
    if state == "same": store.answer_check(check_id, state, last["issue"], last["url"])         # it is still the same issue
    return {"id": check_id, "state": state, **report}


def check_link(link, on_event=lambda event: None, room=None):
    """One model from a pasted link: the same tests and the same memory. No repo, so nothing to post."""
    heard, events = diary(on_event)
    [model] = test_models([link], heard, room)
    report = {"repo": link["repo"], "commit": model.get("commit"), "tested": [model], "engines": [], "issue": None, "paper": write_report(model),
              "seconds": round(events[-1]["t"]), "events": events}
    check_id = uuid.uuid4().hex[:12]
    store.remember_check(check_id, link["repo"], False, "link", report)            # not public: visitors never see it
    return {"id": check_id, "state": "link", **report}


def answer(check_id, yes):
    """The owner has read the draft. Only a yes posts it, and only once."""
    check = store.check(check_id)
    if not check or check["state"] != "draft": raise github.Refused("There is no draft like that waiting. A newer check may have replaced it.")
    if not yes:
        store.answer_check(check_id, "no")
        return None
    number, url = github.post_issue(check["repo"], **check["report"]["issue"], number=store.issue_of(check["repo"]))
    store.answer_check(check_id, "posted", number, url)
    return url


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("repo")
    a = ap.parse_args()
    done = check_and_remember(a.repo, lambda e: e["state"] != "note" and print(f"{e['t']:6.1f} s  {e['step']} {e['state']}", flush=True))
    print(f"\n{done['issue']['title']}\n\n{done['issue']['body']}" if done["issue"] else "\nNothing to report.")
    print(f"\nState: {done['state']}. Took {done['seconds']} s.")
