"""Put the saved runs through today's rules again. What was recorded in them stays as it is.

    python fixtures/reapply_rules.py

This is enough when only main/verdict.py changed. If a test in cleanroom/ changed, record the runs again.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "main"))

from verdict import decide                                 # noqa: E402

if __name__ == "__main__":
    for file in sorted((ROOT / "runs").glob("*.json")):
        if file.name == "index.json": continue
        run = json.loads(file.read_text(encoding="utf8"))
        rounds = [run["first"], *([run["repair"]["second"]] if run["repair"] else [])]
        events = [e for e in run["events"] if e["step"] == "decide"]
        for part, event in zip(rounds, events, strict=True):
            before, found = part["verdict"], decide(part["report"])
            part.update(found)
            event["data"] = found
            print(f"{file.stem}: {before} -> {found['verdict']}")
        file.write_text(json.dumps(run, indent=1), encoding="utf8", newline="\n")
