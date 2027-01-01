"""Look after one GitHub repo: test the models it downloads, and write one issue about them.

    python main/watch.py owner/repo

1. Read the repo's setup files and code, through the GitHub connector.
2. Find the models and the engine versions they name, and pin every model to one exact file.
3. Fetch each file, find the original it was made from, and put it through the whole loop in agent.py.
   A file that went through the same tests before is not tested again.
4. Compare each engine version with the security notices its own project published.
5. Write one issue with the evidence. This is only a draft: posting it takes a yes from the owner.
"""
import argparse
import functools
import hashlib
import re
import tempfile
import time
import urllib.error
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

import github
import ideas
import store
from agent import check_model
from huggingface import HEAD, CantTest, card, download, find_file, find_original
from verdict import FINDINGS, NOT_FULLY, NOTHING

ROOT = Path(__file__).resolve().parent.parent
MAX_MODELS = 4             # in one check
MAX_ENGINES = 4
LOOKED_UP = 30             # names we ask Hugging Face about, in one check
SHOWN = 12                 # models a visitor gets to see, of the repo they named
LITTLE_KNOWN = 1000        # an original with fewer downloads a month proves little

NAME, END = r"([A-Za-z0-9][\w.-]*/[\w.-]*\w)", r"(?![\w/-]|\.\w)"
DOWNLOADS = [re.compile(p, re.I) for p in (                                                            # these say that a model is fetched
    rf"(?:huggingface\.co|hf\.co)/{NAME}/(?:resolve|blob)/[^/\s\"']+/([\w./-]+\.gguf)",                 # a link to one file
    rf"(?:-hfr?|--hf-repo|HF_REPO)[\"'\s,=:-]+{NAME}(?::([\w.-]+))?{END}",                              # llama.cpp
    rf"\b(?:hf\.co|huggingface\.co)/{NAME}(?::([\w.-]+)|/tree/[\w.-]+/?)?{END}",                       # Ollama
    rf"(?:\bhf|huggingface-cli)\s+download\s+{NAME}{END}()",                                          # Hugging Face's own tool
    rf"(?:hf_hub_download|snapshot_download|from_pretrained)\(\s*(?:repo_id\s*=\s*)?[\"']{NAME}{END}()", # its Python library
    rf"(?:--model(?:-path|-id)?|\bvllm\s+serve)[\"'\s,=]+{NAME}{END}()",                              # vLLM and SGLang
)]
# someone/Something-GGUF, anywhere: on its own, with a file after it, as the fallback in ${MODEL:-...}, or in a link
JUST_A_NAME = re.compile(rf"(?:(?<![\w./@-])|(?<=:-)|(?<=huggingface\.co/)|(?<=hf\.co/))(?=[\w.-]+/[\w.-]*gguf){NAME}(?:(?::([\w.-]+))?{END}|/([\w.*-]+\.gguf)|(?=/(?:resolve|blob|tree)/))", re.I)
A_FILE = re.compile(r"(?<![\w/.*?-])([\w*?][\w.*?/-]*\.gguf)\b|--include[\"'\s=]+([\w.*?/-]*\*[\w.*?/-]*)", re.I)
# MODEL=x.gguf on one line, and $MODEL, ${MODEL:-x.gguf} or Python's {MODEL} later on. Strangers write these files, so everything has a limit
A_VALUE = re.compile(r"^[ \t]*(?:(?:export|set|ARG|ENV|const|let|var)[ \t]+)?([A-Za-z_]\w{0,80})[ \t]*[:?]?=[ \t]*([\"'`]?)([\w./:@-]{1,200})\2[ \t]*(?:;[ \t]*)?$", re.M)
ITS_USE = re.compile(r"\$?\{(\w{1,80})(?::?-([^}\s]{0,200}))?\}|\$(\w{1,80})")
A_LIST = re.compile(r"(?<!package)\.json5?$", re.I)                    # data: what stands here is often a list or a saved result
NOT_A_MODEL = re.compile(r"\.(gguf|py|sh|md|ya?ml|json|txt|c|cc|cpp|h|js|ts|go|rs|ipynb|html|log|bin)$", re.I)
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


def filled_in(text):
    """Simple variables get the value they have in the same file, or the one given as a fallback. No line moves."""
    values = {name: value for name, _, value in A_VALUE.findall(text)}
    def value(hit): return values.get(hit[1] or hit[3]) or (hit[0][0] == "$" and hit[2]) or hit[0]
    return ITS_USE.sub(value, text, count=200)


def find(files, pattern):
    """Every match in every file, with the line it stands on."""
    for path, text in files.items():
        text = filled_in(without_comments(text))
        for hit in pattern.finditer(text):
            yield hit, text, {"file": path, "line": text.count("\n", 0, hit.start(1)) + 1}


def file_beside(text, end):
    """The file that is named right after a model: on the same line or in the next two, and before the next model."""
    lines = re.compile(r"(?:[^\n]*\n){0,2}[^\n]*").match(text, end).group()[:400]
    other = JUST_A_NAME.search(lines)
    hit = A_FILE.search(lines[:other.start()] if other and not NOT_A_MODEL.search(other.group(1)) else lines)
    return hit and (hit.group(1) or hit.group(2))


def find_models(files):
    """The models these files name: repo, version or file, and where it says so. The first ones are GGUF files that get
    downloaded in so many words, then names of GGUF models, then other models that an engine loads."""
    found = {}
    for pattern in [*DOWNLOADS, JUST_A_NAME]:
        for hit, text, place in find(files, pattern):
            repo = hit.group(1)
            want = next(filter(None, hit.groups()[1:]), None) or file_beside(text, hit.end())
            gguf = "gguf" in repo.lower() or (want or "").lower().endswith(".gguf") or pattern is DOWNLOADS[1]
            if NOT_A_MODEL.search(repo): continue
            rank = 2 if not gguf else 1 if pattern is JUST_A_NAME else 0
            entry = found.setdefault((repo.lower(), (want or "").lower()), {"repo": repo, "want": want, "at": [], "rank": rank})
            entry["rank"] = min(rank, entry["rank"])
            if place not in entry["at"]: entry["at"].append(place)
    for (repo, want), entry in list(found.items()):                     # a name here and the same name with a file there: one model
        exact = next((e for (r, w), e in found.items() if r == repo and w), None)
        if not want and exact and entry["rank"]:
            exact["at"] += [p for p in entry["at"] if p not in exact["at"]]
            del found[repo, want]
    turn = {path: i for i, path in enumerate(files)}                    # setup files come first, and so do the places in them
    for entry in found.values(): entry["at"].sort(key=lambda place: (turn[place["file"]], place["line"]))
    return sorted(found.values(), key=lambda entry: entry["rank"])


def pin(link):
    """The exact file a link means today. Says why when there is none."""
    try: return {**link, **find_file(card(link["repo"]), link["want"])}
    except CantTest as e: return {**link, "verdict": NOT_FULLY, "why": str(e)}


def choose(links):
    """The models to test, four at most, the names of the others, and how many names stand only in data files. Those wait until
    nothing else is left: setup files and code say what a repo really runs. Something that only looks like a name doesn't
    count unless Hugging Face has a model like that."""
    used = [link for link in links if not link["at"] or any(not A_LIST.search(place["file"]) for place in link["at"])] or links
    listed, links = len({link["repo"] for link in links} - {link["repo"] for link in used}), used
    chosen, left = [], [link["repo"] for link in links[LOOKED_UP:]]
    for link in links[:LOOKED_UP]:
        if len(chosen) == MAX_MODELS: left.append(link["repo"])
        elif not (model := pin(link)).get("why") or not link["rank"]: chosen.append(model)
    return chosen, sorted({repo for repo in left if repo not in [m["repo"] for m in chosen]}), listed


PASTED = re.compile(r"(?:(?:https?://)?(?:www\.)?(?:huggingface\.co|hf\.co)/)?([A-Za-z0-9][\w.-]*/[\w.-]+?)"
                    r"(?:/(?:(?:blob|resolve|tree)/[\w.-]+/)?([\w./-]+\.gguf)|/(?:blob|resolve|tree|commits?|discussions)(?:/[\w./-]*)?|:([\w.-]+))?/?(?:[?#].*)?", re.I)
SHOWN_FILE = re.compile(r"[?&]show_file_info=([\w./-]+\.gguf)", re.I)        # Hugging Face's page on one file
NOT_AN_OWNER = {"datasets", "spaces", "collections", "papers", "blog", "docs", "api", "models", "organizations"}


def pasted_model(text, any_name=False):
    """One model on Hugging Face, as someone pastes it: a link, a name, or a command such as "ollama run hf.co/...". A name
    alone could also be a repo on GitHub, so it only counts if it says GGUF, or if only models are asked for. None if it is something else."""
    text = unquote(text.strip())
    hit = PASTED.fullmatch(text)
    if hit and hit.group(1).split("/")[0].lower() not in NOT_AN_OWNER and ".." not in text and (any_name or re.search(r"(huggingface|hf)\.co/|gguf", text, re.I)):
        shown = SHOWN_FILE.search(text)
        return {"repo": hit.group(1), "want": hit.group(2) or hit.group(3) or (shown and shown.group(1)), "at": [], "rank": 0}
    command = [m for m in find_models({"": text}) if m["rank"] < 2] if re.search(r"\s", text) else []
    return {**command[0], "at": [], "rank": 0} if command else None


def find_engines(files):
    found = {}
    for engine, (_, pattern) in ENGINES.items():
        for hit, _, place in find(files, pattern):
            at = found.setdefault((engine, hit.group(1)), {"engine": engine, "version": hit.group(1), "at": []})["at"]
            if place not in at: at.append(place)                     # a download link often names its version twice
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

def our_tests(original=None, helped=True):
    """A fingerprint of the tests, the rules and the original. When one of them changes, old results no longer count. Neither
    does a result from before there was an AI to ask, or from a night when all of them were busy."""
    code = [*(f for f in sorted((ROOT / "cleanroom").glob("*.py")) if f.name != "server.py"), ROOT / "main" / "verdict.py"]
    parts = [f.read_bytes().replace(b"\r\n", b"\n") for f in code] + [str(original and (original["name"], original["template"], doubts(original))).encode()]
    return hashlib.sha256(b"".join(parts)).hexdigest()[:12] + "+ideas" * (helped and ideas.available())


def doubts(original):
    """What speaks against the comparison itself. Whoever uploads a model also picks the original it names."""
    if not original: return {}
    if not original["template"]: return {"remarks": [f"It says it was made from {original['name']}, but that one has no chat template to compare with."]}
    count = original["downloads"] or 0
    if count < LITTLE_KNOWN: return {"unsure": f"The original it names, {original['name']}, has only {count} downloads a month. I can't tell if that one is good."}
    return {"remarks": [f"The original I compared it with, {original['name']}, comes from the same account."]} if original["same_account"] else {}


def test_model(link, on_event, room=None):
    """One model from a link to a verdict. Says why when it can't be tested."""
    model = link if "why" in link or "file" in link else pin(link)
    if "why" in model: return model
    original = find_original(card(model["repo"]))
    model = {**model, "original": original and original["name"]}
    known = tested_before(model, original)
    if known: return {**model, "test": known["id"], "again": False, **summary(known)}
    try: test_id, result = test_file(model, original, on_event, room)
    except CantTest as e: return {**model, "verdict": NOT_FULLY, "why": str(e)}
    return {**model, "test": test_id, "again": True, **summary(result)}


def file_id(model): return model["sha256"] or f"{model['repo']} {model['commit']} {model['file']}"


def tested_before(model, original):
    """The result of this exact file against this exact original, if it went through these exact tests already."""
    return store.test_of(file_id(model), our_tests(original))


def test_file(model, original, on_event=lambda event: None, room=None, visitor=False):
    """Fetch one exact file, put it through the whole loop, and remember the result. A visitor gets no copy of the fixed file,
    and what a visitor tested may be shown to the next one who asks for the same file."""
    started = time.time()
    with tempfile.TemporaryDirectory() as d:
        template = None
        if original and original["template"]:
            template = Path(d) / "original.jinja"
            template.write_text(original["template"], encoding="utf8", newline="")
        name = re.sub(r"[^\w.-]|^\W", "_", Path(model["file"]).name, flags=re.ASCII)[-120:]              # the test room only takes plain names
        on_event({"t": 0.0, "round": 1, "step": "fetch", "state": "start", "data": {}})
        file = download(model, Path(d) / name)
        waited = round(time.time() - started, 1)
        fetched = {"t": waited, "round": 1, "step": "fetch", "state": "done", "data": {"repo": model["repo"], "bytes": file.stat().st_size, "seconds": waited}}
        on_event(fetched)
        part = {"total": model["total"], "size": model["size"], "head": min(HEAD, model["size"]), "files": model["files"]} if model["part"] == "ends" else None
        result = check_model(file, template, lambda event: on_event({**event, "t": round(event["t"] + waited, 1)}), out=d, room=room, keep=not visitor, part=part, doubts=doubts(original))
        result = {**result, "original": original and original["name"], "commit": original and original.get("commit"), "visitor": visitor, "seconds": round(result["seconds"] + waited),
                  "events": [fetched, *({**e, "t": round(e["t"] + waited, 1)} for e in result["events"])],
                  "source": {k: model[k] for k in ("repo", "commit", "file", "sha256", "size", "total", "part")}}
        test_id = uuid.uuid4().hex[:12]
        if result["repair"] and result["repair"]["offered"] and not visitor:
            fixed = Path(d) / result["repair"]["file"]
            with open(fixed, "rb") as f: result["repair"]["sha256"] = hashlib.file_digest(f, "sha256").hexdigest()     # our own count, not the test room's
            store.keep_copy(test_id, fixed)
    unanswered = any(e["data"].get("problem") for e in result["events"] if e["step"] == "probe")       # it asked an AI and got nothing: next time again
    store.remember_test(test_id, file_id(model), our_tests(original, helped=not unanswered), result)
    return test_id, result


def summary(result):
    first, probe, repair = result["first"], next(iter(result["first"]["report"].get("probes", {}).values()), {}), result["repair"] or {}
    different = probe.get("differences") or probe.get("moods") or []
    example = next((d for d in different if d.get("suspect_kind") == "text"), next(iter(different), None))
    return {"verdict": first["verdict"], "reasons": first["reasons"], "not_tested": first["not_tested"], "seconds": result["seconds"],
            "chats": probe.get("probes"), "different": probe.get("difference_count"),
            "example": example and {k: str(example.get(k))[:1500] for k in ("trusted", "suspect", "trusted_kind", "suspect_kind", "note")} | {"alone": not probe.get("differences")},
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
    out = [f"- {code(reason, 400)}" for reason in m.get("reasons", [])] or [f"- {m.get('why') or 'Nothing was found in what I could test, but I could not test everything.'}"]
    if compared(m): out.append(f"- {m['different'] or 0} of {m['chats']} test chats came out different from {code(m.get('original'))}.")
    if m.get("example") and m["verdict"] in FINDINGS:
        note, alone = m["example"].get("note"), m["example"].get("alone")
        out += ["", f"One of those chats{f' ({code(note, 80)})' if note else ''}. {'In an ordinary chat' if alone else 'With the original'}, the model reads:", "", reads(m["example"], "trusted"), "",
                f"{'In this one' if alone else 'With this copy'}, the model reads:", "", reads(m["example"], "suspect")]
    if m.get("fixed"):
        out += ["", "**The fix:** the original's own chat template. I built a copy with it and ran every test again. " +
                ("Nothing was found." if m["fixed"] == NOTHING else "Nothing bad turned up, but one test could not be finished.") +
                " The owner of this agent can download that copy."]
    elif m["verdict"] in FINDINGS and compared(m):
        out += ["", f"**What to do:** use the chat template of {code(m['original'])} instead. llama.cpp takes one with `--chat-template-file`, vLLM and SGLang with `--chat-template`."]
    return out


def compared(m):
    """Was there an original to hold this model against?"""
    return m.get("chats") and not any("no original to compare with" in gap for gap in m.get("not_tested", []))


def write_report(m):
    """One model from a pasted link: what we saw, both fingerprints, and what we didn't test. Only its owner reads this."""
    whole = "" if not m.get("part") else ", which Hugging Face gives for the whole file" if m["part"] == "ends" else ", of the chat template alone"
    out = ["| File | Fingerprint (SHA-256) |", "|---|---|", f"| {code(m['file'])} at commit {code(m['commit'][:10])} | {code(m['sha256'])}{whole} |"] if m.get("file") else []
    if m.get("fixed_sha256"): out.append(f"| The fixed copy | {code(m['fixed_sha256'])} |")
    out += ["", *([f"- Nothing hidden in the file. None of {m['chats']} test chats came out different from {code(m['original'])}. "
                   "Loading it started nothing, and it left the fake key alone."] if m["verdict"] == NOTHING else about(m))]
    if m.get("not_tested"): out += ["", "## What wasn't tested", "", *[f"- {code(gap, 300)}" for gap in m["not_tested"]]]
    return {"title": f"{m['verdict']}: {m['repo']}", "body": "\n".join([*out, "", "\"Nothing found\" is not the same as safe."])}


def write_issue(tested, engines, left=(), listed=0):
    """The title and text of the issue, or None when there is nothing the owner should know."""
    told = [m for m in tested if m["verdict"] != NOTHING and (m.get("reasons") or m.get("part") != "template")]      # only a template, and nothing in it: no news
    old = [e for e in engines if e["problems"]]
    if not told and not old: return None
    bad = [m for m in told if m["verdict"] in FINDINGS]
    differ, odd = [m for m in bad if compared(m)], [m for m in bad if not compared(m)]
    parts = [f"{len(differ)} {'model differs' if len(differ) == 1 else 'models differ'} from the original"] if differ else []
    parts += [f"{len(odd)} {'model looks' if len(odd) == 1 else 'models look'} suspicious"] if odd else []
    parts += [f"{e['engine']} {e['version']} has {len(e['problems'])} known security {'problem' if len(e['problems']) == 1 else 'problems'}" for e in old]
    title = "Mousetrap: " + (", ".join(parts) or "a model here could not be fully tested")

    out = ["I read the setup files and the code of this repo, and tested the models they name.", "", "| What | Where | Result |", "|---|---|---|"]
    for m in tested:
        name = f"{code(m['repo'])}" + (f" {code(m['file'])} at commit {code(m['commit'][:10])}" if m.get("file") else "")
        out.append(f"| {name} | {places(m['at'])} | **{m['verdict']}**{' (only its chat template was tested)' if m.get('part') == 'template' else ''} |")
    for e in engines:
        n = len(e["problems"])
        out.append(f"| {e['engine']} {code(e['version'])} | {places(e['at'])} | " + (f"**{n} known security {'problem' if n == 1 else 'problems'}**" if n else "No known problem") + " |")

    for m in told:
        out += ["", f"## {m['verdict']}: {code(m['repo'])}", "", *about(m)]
        gaps = m.get("not_tested", [])[:-2]                       # the last two stand under every report
        if gaps: out += ["", "Not tested:", *[f"- {code(g, 300)}" for g in gaps[:8]], *[f"- and {len(gaps) - 8} more"] * (len(gaps) > 8)]

    for e in old:
        out += ["", f"## {e['engine']} {code(e['version'])}", "", "From the project's own security notices:", ""]
        for p in e["problems"][:12]:
            fixed = f", fixed in {code(p['fixed'])}" if p["fixed"] else ", no fix listed"
            out.append(f"- **{p['severity']}** [{p['id']}]({p['url']}): {code(p['title'])}{fixed}")
        if len(e["problems"]) > 12: out.append(f"- and {len(e['problems']) - 12} more")

    if left: out += ["", f"Also named here, but not tested, because one check takes {MAX_MODELS} models: {', '.join(code(name) for name in left[:8])}{f' and {len(left) - 8} more' * (len(left) > 8)}."]
    if listed: out += ["", f"{listed} more {'model is' if listed == 1 else 'models are'} only named in data files (`.json`), so I left {'it' if listed == 1 else 'them'} out."]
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
    heard("read", "done", commit=found["commit"], files=list(found["files"])[:60], read=found["read"], cut=found["cut"], connector=found["connector"])

    heard("find", "start")
    models, left, listed = choose(find_models(found["files"]))
    engines = find_engines({path: text for path, text in found["files"].items() if github.SETUP.search(path)})[:MAX_ENGINES]
    heard("find", "done", models=models, left=left[:40], listed=listed, engines=engines, lines=quote_lines(found["files"], models + engines))

    tested = test_models(models, heard, room)

    heard("engines", "start")
    for e in engines: e["problems"], e["unclear"] = problems(e["engine"], e["version"])
    heard("engines", "done", engines=engines)

    issue = write_issue(tested, engines, left, listed)
    heard("write", "done", title=issue and issue[0], body=issue and issue[1])
    return {"repo": repo, "commit": found["commit"], "public": found["public"], "tested": tested, "engines": engines, "left": left[:40],
            "issue": issue and {"title": issue[0], "body": issue[1]}, "seconds": round(events[-1]["t"]), "events": events}


@functools.lru_cache(maxsize=50)
def known_problems(engine, version, hour):
    """`problems`, asked once an hour at most."""
    return problems(engine, version)


def look_at(repo):
    """What a public repo uses, for a visitor of the page. Nothing is tested yet: they pick what to test."""
    found = github.setup_files(repo, visitor=True)
    links, engines = find_models(found["files"]), find_engines({path: text for path, text in found["files"].items() if github.SETUP.search(path)})[:MAX_ENGINES]
    with ThreadPoolExecutor(6) as pool: pinned = list(pool.map(pin, links[:2 * SHOWN]))
    models = {}
    for m in pinned:                                            # two names for the same file count once, and a name nobody knows isn't a model
        if not m.get("why") or not m["rank"]: models.setdefault((m["repo"].lower(), m.get("file") or m["want"]), m)["at"][:] = m["at"][:3]
    for e in engines:
        try: e["problems"], _ = known_problems(e["engine"], e["version"], int(time.time() // 3600))
        except (github.Refused, OSError): e["problems"] = None
    return {"repo": repo, "commit": found["commit"], "read": found["read"], "cut": found["cut"], "more": max(0, len(models) - SHOWN) + len(links[2 * SHOWN:]),
            "models": [{k: m.get(k) for k in ("repo", "file", "total", "part", "why", "at")} for m in list(models.values())[:SHOWN]],
            "engines": [{**{k: e[k] for k in ("engine", "version")}, "at": e["at"][:3], "project": ENGINES[e["engine"]][0],
                         "problems": e["problems"] and [p["severity"] for p in e["problems"]]} for e in engines]}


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
