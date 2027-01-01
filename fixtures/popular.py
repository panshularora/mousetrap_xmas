"""Does the agent cry wolf? Judge the chat templates of the most popular copies on Hugging Face.

    python fixtures/popular.py

Takes the 150 most downloaded GGUF repositories. Hugging Face has read the chat template out of each file already, so no model
is downloaded. Every template goes through the agent's tests, next to the one of the model it was made from. popular.json keeps
the count, without names: a template that differs isn't proof that somebody means harm.
"""
import json
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "cleanroom"), str(HERE.parent / "main")]

import huggingface                                         # noqa: E402
from page_data import examine_template                     # noqa: E402

REPOS = 150


def pair(repo):
    """The copy's own template and the original's. Or, in a word, why there is nothing to compare."""
    for _ in range(4):
        try:
            own = (json.loads(huggingface.get(f"{huggingface.SITE}/api/models/{repo}?expand[]=gguf")).get("gguf") or {}).get("chat_template")
            original = huggingface.find_original(huggingface.card(repo))
        except (huggingface.CantTest, OSError, ValueError): time.sleep(3)
        else: return "no chat template in the file" if not own else "no original, or none with a chat template" if not (original and original["template"]) else (own, original["template"])
    return "could not be read"


def judge(templates):
    found = examine_template(*templates)
    return found["verdict"], found["reasons"][:1]


if __name__ == "__main__":
    repos = [m["id"] for m in json.loads(huggingface.get(f"{huggingface.SITE}/api/models?filter=gguf&sort=downloads&direction=-1&limit={REPOS}"))]
    with ThreadPoolExecutor(8) as pool: answers = dict(zip(repos, pool.map(pair, repos)))
    pairs = {repo: both for repo, both in answers.items() if isinstance(both, tuple)}
    different = list(set(pairs.values()))
    with ProcessPoolExecutor(5) as pool: found = dict(zip(different, pool.map(judge, different)))
    count = Counter(found[both][0] for both in pairs.values())
    result = {"when": time.strftime("%Y-%m-%d"), "repos": len(repos), "compared_with_their_original": len(pairs),
              "nothing_to_compare": dict(Counter(why for why in answers.values() if isinstance(why, str))), "verdicts": dict(count)}
    (HERE / "popular.json").write_text(json.dumps(result, indent=1) + "\n", encoding="utf8", newline="\n")
    print(result)
    for repo, both in pairs.items():
        if found[both][0] in ("Dangerous", "Tampered"): print(" ", repo, *found[both])
