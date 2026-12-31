"""Let the agent into GitHub, and let it ask an AI for ideas, without giving it a key.

    python deploy/connect.py --org my-org --repo owner/repo
    python deploy/connect.py --org my-org --ai

The first opens GitHub's own page, and you say yes there. The key goes to Fly. No Sprite ever holds it, and this script
never sees it. It asks for your public repos only (--private asks for the private ones too). GitHub has no smaller
permission than that, so Fly closes the rest: only mousetrap-main may use the connector, and only for the repos you name
here. Run it again to name other repos.

The second is optional. It switches on Fly's own connector to OpenRouter, which needs no account and no key of yours. The
agent may only ask questions there (main/ideas.py). What that costs comes off your Fly credit.
"""
import argparse
import json
import re
import sys
import time
import webbrowser

import up

ENGINES = ["sgl-project/sglang", "vllm-project/vllm", "ggml-org/llama.cpp"]    # it reads their security notices, see main/watch.py
ASK = "/api/v1/chat/completions"                                               # ask a question: all it may do at OpenRouter
FORBIDDEN = {"github.py": "/user/repos", "ideas.py": "/api/v1/key"}            # the list of all your repos, and Fly's key: never its business


def doors(repos):
    """Every address on GitHub the agent needs. Fly refuses all the others."""
    ours = [f"/repos/{repo}{part}" for repo in repos for part in ("", "/commits/*", "/git/trees/*", "/git/blobs/*", "/issues", "/issues/*")]
    return ours + [f"/repos/{repo}/security-advisories" for repo in ENGINES]


def connector(org, provider):
    """The connector to this provider on Fly, or None."""
    found = json.loads(up.api(org, "GET", "/v1/oauth/connections"))["connections"]
    return next((c for c in found if c["provider"].startswith(provider)), None)


def close(org, found, addresses):
    """Fly's rule for a connector: only the agent may use it, and only for these addresses."""
    rule = {k: v for k, v in (found["access_policy"] or {}).items() if v}
    if rule and rule.get("name_prefix") != up.MAIN:
        sys.exit("You already have this connector with a rule of its own. Something else may be using it, so this script leaves it alone.")
    up.api(org, "PUT", f"/v1/oauth/connections/{found['id']}", {"access_policy": {"name_prefix": up.MAIN, "allowed_endpoints": addresses}})


def try_it(org, script, *paths):
    """What the agent gets through the connector, and that a test room sees none at all."""
    up.say("Trying it from the inside")
    agent = json.loads(up.inside(org, up.MAIN, "sh", "-c", f"cd {up.FOLDER}/main && ../.venv/bin/python {script} {' '.join([*paths, FORBIDDEN[script]])}"))
    room = json.loads(up.inside(org, up.ROOM, "curl", "-fsS", "http://sprite.internal/v1/gateway/list"))["connections"]
    if room or FORBIDDEN[script] in agent["open"]: sys.exit("The rule doesn't hold. Delete the connector in Fly's dashboard, under Connectors, and look into it first.")
    return agent


def ask_github(org, scope, minutes=10):
    """Opens GitHub's page and waits until you have answered there."""
    link = json.loads(up.api(org, "GET", f"/v1/oauth/github/authorize?scopes={scope}"))["authorize_url"]
    up.say(f"GitHub opens in your browser now. Say yes there. If nothing opens, use this link:\n{link}")
    webbrowser.open(link)
    for _ in range(minutes * 20):
        time.sleep(3)
        if found := connector(org, "github"): return found
    sys.exit("\nNo answer yet, so nothing is connected. Run this again when you are ready.")


def connect_github(org, repos, private):
    found = connector(org, "github") or ask_github(org, "repo" if private else "public_repo")
    up.say(f"Fly's rule: only {up.MAIN} may use it, and only for {' and '.join(repos)}")
    close(org, found, doors(repos))
    paths = [f"/repos/{r}" for r in repos]
    agent = try_it(org, "github.py", *paths)
    print("The test room sees no connector. The agent can't open anything else, such as the list of your repos.")
    for path in paths:
        print(f"The agent can open {path[7:]}." if path in agent["open"] else
              f"The agent can't open {path[7:]} yet. Is the name right{'' if private else ', and is it public'}?")


def connect_ai(org):
    found = connector(org, "openrouter")
    if not found:
        up.say("Switching on Fly's own connector to OpenRouter")
        up.api(org, "POST", "/v1/oauth/connections/provision", {"provider": "openrouter"})
        found = connector(org, "openrouter") or sys.exit("Fly didn't switch it on. Look under Connectors in Fly's dashboard.")
    up.say(f"Fly's rule: only {up.MAIN} may use it, and only to ask questions")
    close(org, found, [ASK])
    agent = try_it(org, "ideas.py")
    print("The test room sees no connector. The agent can't open anything else there.")
    print(f"{agent['by']} answered in {agent['seconds']} seconds." if agent["chats"] else f"The AI gave no idea yet: {agent.get('problem')}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", required=True, help="your organisation on Fly")
    ap.add_argument("--repo", action="append", help="a repo it looks after, owner/repo. You can name more than one")
    ap.add_argument("--private", action="store_true", help="ask GitHub for your private repos too")
    ap.add_argument("--ai", action="store_true", help="let the agent ask an AI for ideas, paid from your Fly credit")
    a = ap.parse_args()
    if not a.repo and not a.ai: ap.error("name a repo with --repo owner/repo, or say --ai")
    if wrong := [r for r in a.repo or [] if not re.fullmatch(r"[\w.-]+/[\w.-]+", r)]: sys.exit(f"Expected a name like owner/repo, not {wrong[0]}.")
    if a.repo: connect_github(a.org, a.repo, a.private)
    if a.ai: connect_ai(a.org)


if __name__ == "__main__": main()
