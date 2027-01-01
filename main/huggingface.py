"""Hugging Face, read-only and without a key: which file a link means, which original it was made from, and the bytes."""
import hashlib
import json
import re
import urllib.error
import urllib.request
from fnmatch import fnmatch
from urllib.parse import quote

SITE = "https://huggingface.co"
REPO = re.compile(r"[\w.-]+/[\w.-]+")
BIGGEST_MODEL = 1_000_000_000          # the test room runs files up to this size. Of a bigger one it gets the two ends
HEAD, TAIL = 40_000_000, 1_000_000     # the chat template was in the first 16 MB of every model we looked at
FIRST_PART = re.compile(r"-00001-of-\d{5}\.gguf$", re.I)
STEPS_UP = 4                           # how far to look for an original: a copy of a copy of a copy
TEMPLATE_FILES = ("chat_template.jinja", "chat_template.json", "tokenizer_config.json")


class CantTest(Exception):
    """This model can't be tested, and why, in words for the owner."""


def get(url, limit=20_000_000, **headers):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "model-test-run", **headers}), timeout=30) as r:
        return r.read(limit).decode("utf8")


def card(repo):
    """What Hugging Face knows about a model: its files, its card, and the commit it is at today."""
    if not REPO.fullmatch(repo): raise CantTest("A model's name looks like Qwen/Qwen3-0.6B.")
    try: return json.loads(get(f"{SITE}/api/models/{repo}?blobs=true"))
    except urllib.error.HTTPError as e: raise CantTest(f"Hugging Face doesn't show this model ({e.code}).") from None


# ---------------------------------------------------------------- the original

def one_of(template):
    """Some makers publish several chat templates with names. The one called default is the one in use."""
    if isinstance(template, list):
        named = {t.get("name"): t.get("template") for t in template if isinstance(t, dict)}
        template = named.get("default") or next(iter(named.values()), None)
    return template if isinstance(template, str) and template.strip() else None


def chat_template(info):
    """The chat template a maker published next to a model, or None. Most keep it at the top, some in a folder."""
    def place(name): return name.count("/"), TEMPLATE_FILES.index(name.rpartition("/")[2])
    files = sorted((f["rfilename"] for f in info["siblings"] if f["rfilename"].rpartition("/")[2] in TEMPLATE_FILES), key=place)
    try:
        for name in files[:6]:
            text = get(f"{SITE}/{info['id']}/resolve/{info['sha']}/{quote(name)}")
            if found := one_of(text if name.endswith(".jinja") else json.loads(text).get("chat_template")): return found
    except urllib.error.HTTPError as e:
        if e.code not in (401, 403): raise
        config = info.get("config") or {}          # the files need a sign-in, but the page about them doesn't
        return one_of(config.get("chat_template_jinja") or (config.get("tokenizer_config") or {}).get("chat_template"))
    return None


def original_template(repo):
    """The official chat template and the exact commit it came from."""
    info = card(repo)
    template = chat_template(info)
    if not template: raise CantTest(f"{repo} has no chat template.")
    return template, info["sha"]


def find_original(info):
    """The model this one says it was made from: the nearest one that has a chat template. None if it names nobody."""
    account, first = info["id"].partition("/")[0], None
    gguf = any(f["rfilename"].lower().endswith(".gguf") for f in info["siblings"])
    if not gguf and not any(t.startswith("base_model:quantized:") for t in info.get("tags", [])): return None      # a model of its own, not a copy
    for _ in range(STEPS_UP):
        named = (info.get("cardData") or {}).get("base_model")
        named = named[0] if isinstance(named, list) and named else named
        if not isinstance(named, str) or not REPO.fullmatch(named): break
        first = first or {"name": named, "template": None}
        try: info = card(named)
        except CantTest: break
        if template := chat_template(info):
            return {"name": info["id"], "commit": info["sha"], "downloads": info.get("downloads"), "template": template,
                    "same_account": info["id"].partition("/")[0] == account}
    return first


# ---------------------------------------------------------------- the file

def which_file(repo, want, files):
    """The file llama.cpp and Ollama would take for this link. Hugging Face is the one that tells them, so we ask it too."""
    if want and (want.lower().endswith(".gguf") or "*" in want):                    # some programs take a pattern
        def last(name): return name.rpartition("/")[2].lower()
        found = [f for f in files if fnmatch(f.lower(), want.lower())] or [f for f in files if fnmatch(last(f), last(want))]
        if not found: raise CantTest(f"There is no file called {want} in there.")
        return min(found, key=lambda f: "mmproj" in f.lower())
    for tag in [want] if want else ["Q4_K_M", "latest"]:
        try: answer = json.loads(get(f"{SITE}/v2/{repo}/manifests/{quote(tag)}", **{"User-Agent": "llama-cpp", "Accept": "application/json"}))
        except (urllib.error.HTTPError, ValueError): continue
        name = (answer.get("ggufFile") or {}).get("rfilename")
        if name in files: return name
    if want: raise CantTest(f"There is no version called {want} in there.")
    return next((f for f in files if "mmproj" not in f.lower()), files[0])


def find_file(info, want=None):
    """One exact file, and how much of it we can test. `part` is None for all of it, "ends" for a model too big for
    the test room, and "template" for a model that isn't a GGUF file."""
    files = {f["rfilename"]: f for f in info["siblings"]}
    ggufs = [name for name in files if name.lower().endswith(".gguf")]
    model = {"repo": info["id"], "commit": info["sha"], "downloads": info.get("downloads")}
    if not ggufs:
        if want: raise CantTest("There is no GGUF file in there.")
        template = chat_template(info)
        if not template: raise CantTest("There is no GGUF file and no chat template in there, so there is nothing to test.")
        data = template.encode()
        return {**model, "file": "chat_template.jinja", "size": len(data), "total": len(data), "sha256": hashlib.sha256(data).hexdigest(), "files": 1, "part": "template"}
    name = which_file(info["id"], want, ggufs)
    size = files[name].get("size") or 0
    parts = [f.get("size") or 0 for other, f in files.items() if re.sub(r"-\d{5}-of-", "-00001-of-", other) == name] if FIRST_PART.search(name) else [size]
    return {**model, "file": name, "size": size, "total": sum(parts), "sha256": (files[name].get("lfs") or {}).get("sha256"),
            "files": len(parts), "part": None if len(parts) == 1 and size <= BIGGEST_MODEL else "ends"}


def ends(size):
    """The stretches of a big file that we fetch: the start with the chat template, and the very end, where extra bytes would sit."""
    return [(0, size)] if size <= HEAD + TAIL else [(0, HEAD), (size - TAIL, size)]


def download(model, to):
    """Fetch the exact file and check its fingerprint. The bytes are passed on, never opened here. Of a big model only
    the two ends are fetched, one after the other, and then there is no fingerprint to check."""
    if model["part"] == "template":
        data = chat_template(card(model["repo"])) or ""
        to.write_bytes(data.encode())
        if hashlib.sha256(data.encode()).hexdigest() != model["sha256"]: raise CantTest("The chat template changed while I was getting it. Try again.")
        return to
    url, seen = f"{SITE}/{model['repo']}/resolve/{model['commit']}/{quote(model['file'])}", hashlib.sha256()
    with open(to, "wb") as f:
        for start, end in ends(model["size"]) if model["part"] else [(0, model["size"])]:
            left = end - start
            request = urllib.request.Request(url, headers={"User-Agent": "model-test-run", "Range": f"bytes={start}-{end - 1}"})
            with urllib.request.urlopen(request, timeout=60) as r:
                while left > 0 and (block := r.read(min(left, 1 << 20))):
                    seen.update(block)
                    f.write(block)
                    left -= len(block)
            if left: raise CantTest("The download stopped early. Try again.")
    if not model["part"] and model["sha256"] not in (None, seen.hexdigest()): raise CantTest("The download didn't match its fingerprint.")
    return to
