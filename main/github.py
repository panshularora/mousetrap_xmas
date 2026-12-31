"""GitHub, through a Sprites connector.

This Sprite holds no GitHub key. It calls an address inside Fly. Fly checks that this Sprite may use the
connector, adds the key, and passes the call on. On a laptop there is no connector: public repos can
still be read, but nothing can be posted.
"""
import base64
import json
import re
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


def call(path, body=None, method=None):
    """One call to GitHub. No key is added here, because there is none here."""
    base = connector()
    if body is not None and not base: raise Refused("There is no GitHub connector here, so nothing can be posted.")
    request = urllib.request.Request((base or PUBLIC) + path, json.dumps(body).encode() if body is not None else None,
                                     {"Accept": "application/vnd.github+json", "Content-Type": "application/json",
                                      "User-Agent": "model-test-run"}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as r: return json.loads(r.read(20_000_000))
    except urllib.error.HTTPError as e:
        try: why = json.loads(e.read(2000)).get("message", "")
        except (ValueError, AttributeError): why = ""
        raise Refused(f"GitHub said {e.code}{f' ({why[:150]})' if why else ''} to {method or ('POST' if body else 'GET')} {path[:120]}.") from None


def setup_files(repo):
    """The setup files of a repo and the exact commit they were read at."""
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
    return {"commit": commit, "public": not info["private"], "files": texts}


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
