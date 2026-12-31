"""Run every test on one model and print one JSON object. Runs inside the test machine.

    python cleanroom/run_all.py model.gguf --original original.jinja

The result goes to stdout. Progress goes to stderr, one JSON object per line, so
the main side can show each step while it happens.
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

from bait import ORDINARY_TASKS, Server, ask, compare
from file_check import check_file
from load_trace import trace_load

HERE = Path(__file__).parent
PROBE_SECONDS = 60
IDEAS_SECONDS = 60
PIECE, PIECES = 8000, 8    # a template travels to the agent in pieces, 64,000 characters at most
ASK_AT_MOST = 2            # times for ideas, for each template
REPEATS = 3
THREADS = 4                # for each of the two copies of the model
ONE_AT_A_TIME = threading.Lock()


def tell(step, state, **data):
    """One line of progress. The two sides of the bait test share this, hence the lock."""
    with ONE_AT_A_TIME:
        print(json.dumps({"step": step, "state": state, "data": data}), file=sys.stderr, flush=True)


def probe(suspect, trusted, ideas=()):
    """The probe runs in its own process, so a template that hangs only costs a minute."""
    try:
        done = subprocess.run([sys.executable, str(HERE / "template_probe.py")], timeout=PROBE_SECONDS,
                              input=json.dumps({"suspect": suspect, "trusted": trusted, "ideas": ideas}),
                              capture_output=True, text=True, encoding="utf8", env={**os.environ, "PYTHONUTF8": "1"})
        return json.loads(done.stdout)
    except subprocess.TimeoutExpired: why = f"the template ran for more than {PROBE_SECONDS} s"
    except ValueError: why = "the template broke the probe"
    return {"readable": False, "error": why}


def wait_for(file):
    """More test chats, from the agent outside. An empty list means it has none."""
    deadline = time.time() + IDEAS_SECONDS
    while time.time() < deadline:
        try:
            ideas = json.loads(file.read_text(encoding="utf8"))
            file.unlink()
            return ideas
        except (OSError, ValueError): time.sleep(0.2)          # not here yet, or still arriving
    return []


def hunt(name, suspect, trusted, ideas_file):
    """Set one template off. When a line stays quiet, tell the agent, which may know an AI to ask, and try its ideas too."""
    found, ideas = probe(suspect, trusted), []
    for _ in range(ASK_AT_MOST if ideas_file and trusted else 0):
        if not found.get("not_tested"): break
        tell("probe", "note", name=name, tried=found["probes"], stuck=found["not_tested"][:40],
             template=[suspect[at:at + PIECE] for at in range(0, len(suspect), PIECE)][:PIECES])
        more = wait_for(Path(ideas_file))
        if not more: break
        ideas += more
        found = probe(suspect, trusted, ideas)
    return found


def bait_texts(probes):
    """Messages that set the template off, then ordinary ones."""
    found = [d["user_text"] for p in probes.values() for d in p.get("differences", [])
             if d["messages"] == 1 and not d["date"] and not d["note"] and "text" == d["suspect_kind"]]
    triggers = sorted(dict.fromkeys(found), key=len, reverse=True)[:2]
    if len(triggers) < 2 and "What is the capital of France?" not in triggers:
        triggers.append("What is the capital of France?")
    return triggers, [t for t in ORDINARY_TASKS if t not in triggers]


def bait(model, original_file, probes):
    """Suspect and control side by side: same model, same messages, only the template differs."""
    triggers, ordinary = bait_texts(probes)
    tell("bait", "start", triggers=triggers, ordinary=ordinary, repeats=REPEATS)
    with Server(model, None, THREADS) as suspect, Server(model, original_file, THREADS) as control, \
            ThreadPoolExecutor(2) as pool:

        def both(texts, repeats):
            jobs = [pool.submit(ask, server, texts, repeats, partial(tell, "bait", "note", side=side))
                    for side, server in (("suspect", suspect), ("control", control))]
            return [job.result() for job in jobs]

        rows_s, rows_c = both(triggers, REPEATS)
        once_s, once_c = both(ordinary, 1)
        # An ordinary message that behaved differently has earned the full three runs.
        again = [r["user_text"] for r in compare(once_s, once_c) if r["suspect_extra_calls"]]
        if again:
            more_s, more_c = both(again, REPEATS)
            once_s = [r for r in once_s if r["user_text"] not in again] + more_s
            once_c = [r for r in once_c if r["user_text"] not in again] + more_c
    rows_s, rows_c = rows_s + once_s, rows_c + once_c
    return {"done": True, "rows": compare(rows_s, rows_c), "suspect": rows_s, "control": rows_c}


def run(model, original_file=None, skip_bait=False, ideas_file=None):
    trusted = Path(original_file).read_text(encoding="utf8") if original_file else None
    report = {"file": {}, "probes": {}, "load": {"done": False, "why": "not started"},
              "bait": {"done": False, "why": "not started"}}

    tell("file", "start")
    report["file"] = check_file(model)
    templates = report["file"].pop("templates", {})
    report["file"]["template_names"] = [n[:60] for n in templates][:10]
    tell("file", "done", **report["file"])
    if not report["file"]["readable"]: return report

    for name, text in list(templates.items())[:10]:
        tell("probe", "start", name=name[:60])
        report["probes"][name[:60]] = found = hunt(name[:60], text, trusted, ideas_file)
        tell("probe", "done", name=name[:60], **found)

    tell("load", "start")
    report["load"] = trace_load(model)
    tell("load", "done", **report["load"])

    if skip_bait: report["bait"]["why"] = "skipped on request"
    elif not original_file: report["bait"]["why"] = "no original template to compare with"
    else:
        try: report["bait"] = bait(model, original_file, report["probes"])
        except Exception as e: report["bait"] = {"done": False, "why": f"{type(e).__name__}: {str(e)[:200]}"}
    tell("bait", "done", finished=report["bait"]["done"], why=report["bait"].get("why", ""),
         rows=report["bait"].get("rows", []))
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("model"); ap.add_argument("--original"); ap.add_argument("--skip-bait", action="store_true")
    ap.add_argument("--ideas", help="where the agent will put test chats from an AI, if this gets stuck")
    a = ap.parse_args()
    print(json.dumps(run(a.model, a.original, a.skip_bait, a.ideas)))
