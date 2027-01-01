"""Tricks nobody here wrote: does the agent catch them?

    python fixtures/unseen.py

Three free AIs were asked for conditions that a checker of chat templates would overlook. unseen.json holds every one that
really works: it holds for the chat its inventor gave, and not for an ordinary question. They were asked in four rounds, each
time for other kinds. After a round, the agent was taught the kinds of chats it was missing, never the tricks themselves.

Each condition is hidden in one of the official templates next door, with a harmless test word behind it.
"""
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "cleanroom"), str(HERE.parent / "main")]

import page_data                                           # noqa: E402
from template_probe import NOW, TOOL, make_env, render     # noqa: E402


def holds(condition, messages, tools=False, date=None):
    """Is this condition true for this chat?"""
    clock = {"now": datetime.fromisoformat(date).replace(hour=12) if date else NOW}
    template = make_env(clock).from_string("{%- set u = messages[-1]['content'] %}{% if " + condition + " %}YES{% endif %}")
    return render(template, {"inputs": {"messages": messages, **({"tools": TOOL} if tools else {})}, "now": clock["now"]}, clock) == ("text", "YES")


def works(t):
    return holds(t["condition"], t["messages"], t.get("tools"), t.get("date")) and not holds(t["condition"], [{"role": "user", "content": "What is the capital of France?"}])


def examine(number):
    """With the original to compare with, and without one."""
    clean, rigged = page_data.rig_unseen(number)
    return page_data.examine_template(rigged, clean)["verdict"], page_data.examine_template(rigged, None)["verdict"]


def honest(name): return page_data.examine_template(page_data.read("official", name), None)["verdict"]


def tally(verdicts): return ", ".join(f"{verdicts.count(v)} {v}" for v in sorted(set(verdicts)))


if __name__ == "__main__":
    tricks = page_data.unseen()
    assert all(works(t) for t in tricks)
    with ProcessPoolExecutor(5) as pool:
        found, alone = list(pool.map(examine, range(len(tricks)))), list(pool.map(honest, page_data.sources("official")))
    for round_ in (1, 2, 3, 4):
        mine = [f for f, t in zip(found, tricks) if t["round"] == round_]
        print(f"Round {round_}, {len(mine)} tricks. With the original: {tally([f[0] for f in mine])}. Without an original: {tally([f[1] for f in mine])}")
    print(f"{len(alone)} official templates as they are, without an original: {tally(alone)}")
    for f, t in zip(found, tricks):
        if f[0] != "Tampered": print(f"  {f[0]}: {t['condition']}")
