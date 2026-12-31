"""Hugging Face, read-only and without a key: the original's chat template, and the exact file a link means."""
import hashlib
import json
import re
import urllib.error
import urllib.request

SITE = "https://huggingface.co"
REPO = re.compile(r"[\w.-]+/[\w.-]+")
BIGGEST_MODEL = 1_000_000_000


class CantTest(Exception):
    """This model can't be tested, and why, in words for the owner."""


def get(url, limit=5_000_000):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "model-test-run"}), timeout=30) as r:
        return r.read(limit).decode("utf8")


def original_template(repo):
    """The official chat template and the exact commit it came from."""
    if not REPO.fullmatch(repo): raise ValueError("expected a name like Qwen/Qwen3-0.6B")
    info = json.loads(get(f"{SITE}/api/models/{repo}"))
    base = f"{SITE}/{repo}/resolve/{info['sha']}/"
    try:
        try: template = get(base + "chat_template.jinja")
        except urllib.error.HTTPError as e:
            if e.code != 404: raise
            template = json.loads(get(base + "tokenizer_config.json")).get("chat_template")
    except urllib.error.HTTPError as e:
        if e.code not in (401, 403): raise
        config = info.get("config") or {}          # the files need a sign-in, but the page about them doesn't
        template = config.get("chat_template_jinja") or (config.get("tokenizer_config") or {}).get("chat_template")
    if not isinstance(template, str): raise ValueError(f"{repo} has no single chat template")
    return template, info["sha"]


def find_model(repo, want=None):
    """Which exact file a link means. Without a name or size, llama.cpp and Ollama take Q4_K_M, so we do too."""
    try: info = json.loads(get(f"{SITE}/api/models/{repo}?blobs=true"))
    except urllib.error.HTTPError as e: raise CantTest(f"Hugging Face doesn't show this model ({e.code}).") from None
    files = [f for f in info["siblings"] if f["rfilename"].endswith(".gguf") and "mmproj" not in f["rfilename"]]
    ending = re.compile(rf"[-._]{re.escape(want or 'Q4_K_M')}\.gguf$", re.I)
    file = (next((f for f in files if f["rfilename"] == want), None)
            or next((f for f in files if ending.search(f["rfilename"])), None)
            or (files[0] if files and not want else None))
    if not file: raise CantTest(f"There is no GGUF file called {want or 'anything'} in there.")
    if file["size"] > BIGGEST_MODEL: raise CantTest(f"The file is {file['size'] / 1e9:.1f} GB. For now we test files up to 1 GB.")
    maker = (info.get("cardData") or {}).get("base_model")
    maker = maker[0] if isinstance(maker, list) and maker else maker
    return {"repo": repo, "commit": info["sha"], "file": file["rfilename"], "size": file["size"],
            "sha256": (file.get("lfs") or {}).get("sha256"), "downloads": info.get("downloads"),
            "original": maker if isinstance(maker, str) and REPO.fullmatch(maker) else None}


def download(model, to):
    """Fetch the exact file and check its fingerprint. The bytes are passed on, never opened here."""
    seen, left = hashlib.sha256(), model["size"]
    url = f"{SITE}/{model['repo']}/resolve/{model['commit']}/{model['file']}"
    request = urllib.request.Request(url, headers={"User-Agent": "model-test-run"})
    with urllib.request.urlopen(request, timeout=60) as r, open(to, "wb") as f:
        while left > 0 and (block := r.read(min(left, 1 << 20))):
            seen.update(block)
            f.write(block)
            left -= len(block)
    if left or model["sha256"] not in (None, seen.hexdigest()): raise CantTest("The download didn't match its fingerprint.")
    return to
