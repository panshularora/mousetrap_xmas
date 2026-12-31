"""How often does an AI solve what our own rules can't? Not part of the agent.

    python fixtures/measure_ideas.py --org your-org --rounds 3

Takes every rigged template with a line that our own test chats leave quiet, and gives the AI two tries, like the agent
does. The AI is asked on the agent's Sprite, the only place that may use the connector. The templates run here.
"""
import argparse
import base64
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "main"), str(ROOT / "fixtures"), str(ROOT / "cleanroom"), str(ROOT / "deploy")]

import page_data                                           # noqa: E402
from template_probe import probe_template                  # noqa: E402
from up import FLY, MAIN                                   # noqa: E402

TRIES = 2
THERE = """
import base64, json, sys
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, "/home/sprite/mousetrap/main")
import ideas
with ThreadPoolExecutor(4) as pool: print("ANSWER" + json.dumps(list(pool.map(lambda job: ideas.suggest(*job), json.loads(base64.b64decode("%s"))))))
"""


def ask(org, jobs):
    """Ask for all of them at once, from inside the agent's Sprite."""
    code = THERE % base64.b64encode(json.dumps(jobs).encode()).decode()
    done = subprocess.run([FLY, "sprites", "exec", "-o", org, "-s", MAIN, "--no-port-forward", "--timeout", "90s", "--stdin", "--",
                           "/home/sprite/mousetrap/.venv/bin/python", "-W", "ignore", "-"], input=code, capture_output=True, text=True, encoding="utf8")
    line = next((line for line in done.stdout.splitlines() if line.startswith("ANSWER")), None)
    if not line: sys.exit(done.stderr[-800:] or done.stdout[-800:])
    return json.loads(line.removeprefix("ANSWER"))


def one_round(org, templates, original):
    """Which of these come out different once the AI's chats are tried too, and at which try."""
    before, solved, quiet = {name: [] for name in templates}, {}, {name: probe_template(text, original)["not_tested"] for name, text in templates.items()}
    for number in range(1, TRIES + 1):
        open_ = [name for name in templates if quiet[name]]
        if not open_: break
        for name, said in zip(open_, ask(org, [[templates[name], quiet[name][:40], before[name]] for name in open_])):
            before[name] += said["chats"]
            found = probe_template(templates[name], original, before[name])
            quiet[name] = found["not_tested"]
            if found["difference_count"]: solved.setdefault(name, number)
            words = [m["content"] for chat in said["chats"] for m in chat["messages"] if m["role"] == "user"]
            print(f"  try {number}, {name}: {said['by']}, {said['seconds']} s, {'solved' if name in solved else 'not solved'}. {said.get('problem') or ascii(words)[:150]}", flush=True)
    return solved


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", required=True); ap.add_argument("--rounds", type=int, default=3)
    a = ap.parse_args()
    original = page_data.make_rigged.official()
    hard = {name: case[0] for name, case in page_data.rigged_cases().items() if probe_template(case[0], original)["not_tested"]
            and page_data.examine_template(case[0], original)["verdict"] == "Not fully tested"}
    print(f"{len(hard)} rigged templates with a line our own chats leave quiet: {', '.join(hard)}", flush=True)
    rounds = [one_round(a.org, hard, original) for _ in range(a.rounds)]
    for name in hard: print(f"{name}: solved in {sum(name in r for r in rounds)} of {a.rounds} rounds, {sum(r.get(name) == 1 for r in rounds)} of them at the first try")
