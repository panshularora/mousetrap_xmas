"""Let the agent into GitHub without giving it a key.

    python deploy/connect.py --org my-org --repo owner/repo

It opens GitHub's own page, and you say yes there. The key goes to Fly. No Sprite ever holds it, and this script never
sees it. It asks for your public repos only (--private asks for the private ones too). GitHub has no smaller permission
than that, so Fly closes the rest: only mousetrap-main may use the connector, and only for the repos you name here.

Run it again to name other repos.
"""
import argparse
import json
import re
import sys
import time
import webbrowser

import up

ENGINES = ["sgl-project/sglang", "vllm-project/vllm", "ggml-org/llama.cpp"]    # it reads their security notices, see main/watch.py
FORBIDDEN = "/user/repos"                                                      # the list of all your repos: never its business


def doors(repos):
    """Every address on GitHub the agent needs. Fly refuses all the others."""
    ours = [f"/repos/{repo}{part}" for repo in repos for part in ("", "/commits/*", "/git/trees/*", "/git/blobs/*", "/issues", "/issues/*")]
    return ours + [f"/repos/{repo}/security-advisories" for repo in ENGINES]


def connector(org):
    """The GitHub connector on Fly, or None."""
    found = json.loads(up.api(org, "GET", "/v1/oauth/connections"))["connections"]
    return next((c for c in found if c["provider"].startswith("github")), None)


def ask_github(org, scope, minutes=10):
    """Opens GitHub's page and waits until you have answered there."""
    link = json.loads(up.api(org, "GET", f"/v1/oauth/github/authorize?scopes={scope}"))["authorize_url"]
    up.say(f"GitHub opens in your browser now. Say yes there. If nothing opens, use this link:\n{link}")
    webbrowser.open(link)
    for _ in range(minutes * 20):
        time.sleep(3)
        if found := connector(org): return found
    sys.exit("\nNo answer yet, so nothing is connected. Run this again when you are ready.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", required=True, help="your organisation on Fly")
    ap.add_argument("--repo", required=True, action="append", help="a repo it looks after, owner/repo. You can name more than one")
    ap.add_argument("--private", action="store_true", help="ask GitHub for your private repos too")
    a = ap.parse_args()
    if wrong := [r for r in a.repo if not re.fullmatch(r"[\w.-]+/[\w.-]+", r)]: sys.exit(f"Expected a name like owner/repo, not {wrong[0]}.")

    found = connector(a.org) or ask_github(a.org, "repo" if a.private else "public_repo")
    rule = {k: v for k, v in (found["access_policy"] or {}).items() if v}
    if rule and rule.get("name_prefix") != up.MAIN:
        sys.exit("You already have a GitHub connector with a rule of its own. Something else may be using it, so this script leaves it alone.")

    up.say(f"Fly's rule: only {up.MAIN} may use it, and only for {' and '.join(a.repo)}")
    up.api(a.org, "PUT", f"/v1/oauth/connections/{found['id']}", {"access_policy": {"name_prefix": up.MAIN, "allowed_endpoints": doors(a.repo)}})

    up.say("Trying it from the inside")
    paths = [f"/repos/{r}" for r in a.repo]
    agent = json.loads(up.inside(a.org, up.MAIN, "sh", "-c", f"cd {up.FOLDER}/main && ../.venv/bin/python github.py {' '.join(paths)} {FORBIDDEN}"))
    room = json.loads(up.inside(a.org, up.ROOM, "curl", "-fsS", "http://sprite.internal/v1/gateway/list"))["connections"]
    if room or FORBIDDEN in agent["open"]: sys.exit("The rule doesn't hold. Delete the connector in Fly's dashboard, under Connectors, and look into it first.")
    print("The test room sees no connector. The agent can't open anything else, such as the list of your repos.")
    for path in paths:
        print(f"The agent can open {path[7:]}." if path in agent["open"] else
              f"The agent can't open {path[7:]} yet. Is the name right{'' if a.private else ', and is it public'}?")


if __name__ == "__main__": main()
