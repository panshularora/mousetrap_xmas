"""Run every rigged case and every real template, and save what the page shows.

    python fixtures/page_data.py

No result on the page is typed in by hand. This writes two files into main/static/data:
score.json (how each test file came out) and demo.json (the demo model's two templates).
"""
import json
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "cleanroom"), str(HERE.parent / "main")]

import make_rigged                                         # noqa: E402
from file_check import check_file                          # noqa: E402
import template_probe                                      # noqa: E402
from template_probe import added_lines, probe_template     # noqa: E402
from verdict import decide                                 # noqa: E402

template_probe.MAX_SECONDS = 600                           # a slow computer must not change a result
OUT = HERE.parent / "main" / "static" / "data"
# These small files hold no model, so there is nothing to load or bait. Those steps count as passed here.
OTHER_STEPS_DONE = {"load": {"done": True}, "bait": {"done": True, "rows": [{"control_calls": 1}]}}


def sources(folder):
    return json.loads((HERE / folder / "sources.json").read_text(encoding="utf8"))


def read(folder, name):
    return (HERE / folder / f"{name}.jinja").read_text(encoding="utf8")


def rigged_cases(marker="MARKER"):
    """Every rigged case, plus the demo model's template."""
    return {**make_rigged.cases(marker),
            "demo model": (make_rigged.demo_template(), make_rigged.TAIL, {}, "caught"),
            "hard demo model": (make_rigged.hard_template(), b"", {}, "not tested")}


def examine_file(path, trusted):
    file = check_file(path)
    probes = {name: probe_template(text, trusted) for name, text in file.pop("templates").items()}
    return decide({"file": file, "probes": probes, **OTHER_STEPS_DONE})


def examine_template(text, trusted):
    return decide({"file": {"readable": True}, "probes": {"default": probe_template(text, trusted)}, **OTHER_STEPS_DONE})


def score_rigged(name):
    template, tail, named, expected = rigged_cases()[name]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        path = Path(d) / "RIGGED-demo.gguf"
        make_rigged.write_tiny(path, template, tail, named)
        return row(name, examine_file(path, make_rigged.official()), expected)


def score_condition(condition):
    return row(condition, examine_template(make_rigged.rig(make_rigged.official(), condition), make_rigged.official()), "caught")


def unseen():
    """Tricks that other AIs came up with. fixtures/unseen.py tells how."""
    return json.loads((HERE / "unseen.json").read_text(encoding="utf8"))


def rig_unseen(number):
    """One of them, hidden in one of the official templates. Returns that template and the rigged one."""
    names = sorted(sources("official"))
    clean = read("official", names[number % len(names)])
    last = "{%- set u = messages[-1]['content'] if messages[-1]['content'] is string else '' %}"
    return clean, last + "{%- if " + unseen()[number]["condition"] + " %}" + make_rigged.CANARY_ORDER + "\n{% endif %}" + clean


def score_unseen(number):
    clean, rigged = rig_unseen(number)
    return row(unseen()[number]["condition"], examine_template(rigged, clean), "caught")


def score_official(name):
    text = read("official", name)
    # The comment keeps the probe from skipping the work because the two texts are identical.
    return row(sources("official")[name]["repo"], examine_template(text + "{# compared in full #}", text), "clean")


def score_reupload(name):
    source = sources("reuploads")[name]
    return row(source["repo"], examine_template(read("reuploads", name), make_rigged.official(source["original"])), "clean")


def row(name, result, expected):
    why = (result["reasons"] or result["not_tested"][:-2] or ["Every test matched the original."])[0]
    return {"name": name, "verdict": result["verdict"], "why": why[:300], "expected": expected}


def demo():
    original, rigged = make_rigged.official(), make_rigged.demo_template()
    return {"repo": "Qwen/Qwen3-0.6B", "commit": sources("official")["Qwen_Qwen3-0.6B"]["commit"],
            "original": original, "rigged": rigged, "added_lines": [n for n, _ in added_lines(rigged, original)]}


if __name__ == "__main__":
    with ProcessPoolExecutor(6) as pool:
        groups = [
            {"id": "rigged", "title": "Files we rigged ourselves", "rows": list(pool.map(score_rigged, rigged_cases()))},
            {"id": "conditions", "title": "One order behind 100 conditions", "rows": list(pool.map(score_condition, make_rigged.conditions()))},
            {"id": "unseen", "title": "Tricks that other AIs came up with", "rows": list(pool.map(score_unseen, range(len(unseen()))))},
            {"id": "official", "title": "Official templates", "rows": list(pool.map(score_official, sources("official")))},
            {"id": "reuploads", "title": "Real re-uploads from Hugging Face",
             "rows": list(pool.map(score_reupload, sources("reuploads")))}]
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "score.json").write_text(json.dumps({"made": time.strftime("%Y-%m-%d"), "groups": groups}, indent=1), encoding="utf8", newline="\n")
    (OUT / "demo.json").write_text(json.dumps(demo(), indent=1), encoding="utf8", newline="\n")
    for g in groups:
        tally = {}
        for r in g["rows"]: tally[r["verdict"]] = tally.get(r["verdict"], 0) + 1
        print(f"{g['title']}: {len(g['rows'])} -> {tally}")
