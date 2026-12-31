"""GitHub, through a Sprites connector.

This Sprite holds no GitHub key. It calls an address inside Fly. Fly checks that this Sprite may use the
connector, and for this address, then adds the key and passes the call on. Without a connector, or for a
repo it may not open, public repos can still be read the way anyone can, but nothing can be posted.
"""
import base64
import json
import re
import sys
import urllib.error
import urllib.request
from urllib.parse import quote

GATEWAY = "http://sprite.internal/v1/gateway/list"
PUBLIC = "https://api.github.com"
REPO = re.compile(r"[\w.-]{1,100}/[\w.-]{1,100}")
MAX_FILES = 40
MAX_FILE = 200_000
# The files that say what a repo downloads and runs.
SETUP = re.compile(r"(^|/)((docker-)?compose[\w.-]*\.ya?ml|Dockerfile[\w.-]*|Modelfile[\w.-]*|Makefile|Procfile"
                   r"|requirements[\w.-]*\.txt|pyproject\.toml|[\w.-]+\.(sh|ps1|bat|service|ya?ml|env\.example))$", re.I)


class Refused(Exception):
    """GitHub or the connector said no, in words for the owner."""


def connector():
    """The address of our GitHub connector, or None where there isn't one."""
    try:
        with urllib.request.urlopen(GATEWAY, timeout=5) as r: found = json.load(r)
    except (OSError, ValueError): return None
    return next((c["gateway_base_url"] for c in found.get("connections", []) if str(c.get("provider")).startswith("github")), None)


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


def setup_files(repo):
    """The setup files of a repo, the exact commit they were read at, and whether our connector opened the door."""
    if not REPO.fullmatch(repo): raise Refused("Expected a name like owner/repo.")
    try: info = call(f"/repos/{repo}")
    except Refused as e:
        if "GitHub said 404" not in str(e): raise
        why = "and that the connector may read this repo" if connector() else "and that the repo is public. Without a connector I can't read a private one"
        raise Refused(f"GitHub can't find {repo}. Check the spelling, {why}.") from None
    commit = call(f"/repos/{repo}/commits/{quote(info['default_branch'], safe='')}")["sha"]
    tree = call(f"/repos/{repo}/git/trees/{commit}?recursive=1")["tree"]
    chosen = [f for f in tree if f["type"] == "blob" and SETUP.search(f["path"]) and f.get("size", 0) <= MAX_FILE][:MAX_FILES]
    texts = {f["path"]: base64.b64decode(call(f"/repos/{repo}/git/blobs/{f['sha']}")["content"]).decode("utf8", "replace")
             for f in chosen}
    return {"commit": commit, "public": not info["private"], "files": texts, "connector": opens(f"/repos/{repo}")}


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
