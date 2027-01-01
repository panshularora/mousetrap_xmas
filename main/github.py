"""GitHub, through a Sprites connector.

This Sprite holds no GitHub key. It calls an address inside Fly. Fly checks that this Sprite may use the
connector, and for this address, then adds the key and passes the call on. Without a connector, or for a
repo it may not open, public repos can still be read the way anyone can, but nothing can be posted.
"""
import base64
import json
import re
import sys
import tarfile
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from connectors import address

PUBLIC = "https://api.github.com"
REPO = re.compile(r"[\w.-]{1,100}/[\w.-]{1,100}")
MAX_FILES = 80                         # through the connector, which opens one file at a time
MAX_FILE = 200_000                     # a longer file is data, not something a person wrote
MAX_REPO = 1_500_000_000               # unpacked. Of a bigger repo we read the start
# The files that say what a repo downloads and runs: its setup files, and then its code.
SETUP = re.compile(r"(^|/)((docker-)?compose[\w.-]*\.ya?ml|[\w.-]*(?:Docker|Container)file[\w.-]*|Modelfile[\w.-]*|Makefile|Procfile|justfile"
                   r"|requirements[\w.-]*\.txt|pyproject\.toml|[\w.-]+\.(sh|ps1|bat|service|ya?ml)|[\w.-]*env\.(example|sample|template))$", re.I)
CODE = re.compile(r"\.(py|ipynb|[cm]?[jt]sx?|go|rs|java|kt|cs|swift|rb|php|lua|c|h|cc|cpp|hpp|toml|json5?|ini|cfg|conf|nix|tf)$", re.I)
# Tests, documents and other people's code name models that nobody here runs.
ASIDE = re.compile(r"(^|/)(tests?|__tests__|testdata|docs?|node_modules|vendor|third[_-]party|site-packages|locales?|i18n|dist)/"
                   r"|(^|/)(test_|conftest)[^/]*$|[._-](test|spec)s?\.\w+$|(^|/)package-lock\.json$|\.min\.js$", re.I)
TELLING = re.compile(r"gguf|huggingface|hf\.co|from_pretrained|snapshot_download|vllm|sglang|llama", re.I)      # code without any of these names no model


class Refused(Exception):
    """GitHub or the connector said no, in words for the owner."""


def connector():
    """The address of our GitHub connector, or None where there isn't one."""
    return address("github")


def send(base, path, body=None, method=None):
    """One call to GitHub. No key is added here, because there is none here."""
    request = urllib.request.Request(base + path, json.dumps(body).encode() if body is not None else None,
                                     {"Accept": "application/vnd.github+json", "Content-Type": "application/json",
                                      "User-Agent": "model-test-run"}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as r: return json.loads(r.read(20_000_000))
    except urllib.error.HTTPError as e:
        try:
            answer = json.loads(e.read(2000))
            why = str(answer.get("message") or answer.get("error") or "")
        except (ValueError, AttributeError): why = ""
        raise Refused(f"GitHub said {e.code}{f' ({why[:150]})' if why else ''} to {method or ('POST' if body else 'GET')} {path[:120]}.") from None


def call(path, body=None, method=None):
    """Through our connector if it may open this address. If not, reading still works the way anyone can read."""
    base = connector()
    if base:
        try: return send(base, path, body, method)
        except Refused as no:
            if body is not None or "GitHub said 403" not in str(no): raise
    elif body is not None: raise Refused("There is no GitHub connector here, so nothing can be posted.")
    return send(PUBLIC, path)


def opens(path):
    """May our connector open this address? Fly decides, from the short list in deploy/connect.py."""
    base = connector()
    try: return bool(base and send(base, path) is not None)
    except Refused: return False


def order(path, size):
    """Which files to read, and which first: setup files, then code, and the ones near the top before those deep inside. None: not at all."""
    if size > MAX_FILE or not (setup := SETUP.search(path)) and (not CODE.search(path) or ASIDE.search(path)): return None
    return not setup, path.count("/"), path


def one_by_one(repo, commit):
    """Every file with a call of its own. This is how the connector reads."""
    tree = call(f"/repos/{repo}/git/trees/{commit}?recursive=1")["tree"]
    chosen = sorted((place, f) for f in tree if f["type"] == "blob" and (place := order(f["path"], f.get("size", 0))))
    with ThreadPoolExecutor(8) as pool:
        blobs = pool.map(lambda f: call(f"/repos/{repo}/git/blobs/{f['sha']}")["content"], [f for _, f in chosen[:MAX_FILES]])
        return {f["path"]: base64.b64decode(blob).decode("utf8", "replace") for (_, f), blob in zip(chosen, blobs)}, len(chosen) > MAX_FILES


def all_at_once(repo, commit):
    """A public repo as one packed file, the way anyone can download it. It is read while it arrives: nothing is written to disk."""
    texts = {}
    request = urllib.request.Request(f"{PUBLIC}/repos/{repo}/tarball/{commit}", headers={"User-Agent": "model-test-run"})
    try:
        with urllib.request.urlopen(request, timeout=60) as r, tarfile.open(fileobj=r, mode="r|gz") as tar:
            for item in tar:
                if item.offset > MAX_REPO: return texts, True
                path = item.name.partition("/")[2]
                if item.isfile() and order(path, item.size): texts[path] = tar.extractfile(item).read().decode("utf8", "replace")
    except (urllib.error.URLError, tarfile.TarError, OSError) as e: raise Refused(f"GitHub stopped while I was reading {repo} ({type(e).__name__}). Try again.") from None
    return texts, False


def setup_files(repo):
    """What a repo says about the models it uses: its setup files, and the code that names a model. Also the exact commit,
    how many files were read, whether that was all of them, and whether our connector opened the door."""
    if not REPO.fullmatch(repo): raise Refused("Expected a name like owner/repo.")
    try: info = call(f"/repos/{repo}")
    except Refused as e:
        if "GitHub said 404" not in str(e): raise
        why = "and that the connector may read this repo" if connector() else "and that the repo is public. Without a connector I can't read a private one"
        raise Refused(f"GitHub can't find {repo}. Check the spelling, {why}. If you meant a model, paste its link from huggingface.co.") from None
    commit, ours = call(f"/repos/{repo}/commits/{quote(info['default_branch'], safe='')}")["sha"], opens(f"/repos/{repo}")
    texts, cut = (one_by_one if ours or info["private"] else all_at_once)(repo, commit)
    telling = sorted((path for path, text in texts.items() if SETUP.search(path) or TELLING.search(text)), key=lambda path: order(path, 0))
    return {"commit": commit, "public": not info["private"], "files": {path: texts[path] for path in telling}, "read": len(texts), "cut": cut, "connector": ours}


def security_notices(repo):
    """The security notices a project published about itself."""
    return [n for n in call(f"/repos/{repo}/security-advisories?per_page=100") if n.get("state") == "published"]


def post_issue(repo, title, body, number=None):
    """Open an issue, or update the one we opened before. Returns its number and address."""
    text = {"title": title, "body": body}
    if number:
        try:
            if call(f"/repos/{repo}/issues/{number}").get("state") == "open":
                done = call(f"/repos/{repo}/issues/{number}", text, "PATCH")
                return done["number"], done["html_url"]
        except Refused: pass                       # it was deleted: open a new one
    done = call(f"/repos/{repo}/issues", text)
    return done["number"], done["html_url"]


if __name__ == "__main__":
    # deploy/connect.py runs this on the agent's Sprite, to see from the inside what Fly lets through.
    print(json.dumps({"connector": connector() is not None, "open": [path for path in sys.argv[1:] if opens(path)]}))
