"""How much do people rely on re-uploaded models? Ask Hugging Face, and save what the page shows.

    python fixtures/count_reuploads.py

Takes the 100 most downloaded GGUF repositories and counts how many were published by someone
other than the maker of the model inside. Uses the public API, without an account.
"""
import json
import re
import time
import urllib.request
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "main" / "static" / "data" / "reuploads.json"
API = "https://huggingface.co/api/models?filter=gguf&sort=downloads&direction=-1&limit=100"
PAGE = "https://huggingface.co/models?library=gguf"          # the only place that shows the total


def fetch(url):
    with urllib.request.urlopen(url, timeout=30) as r:
        return r.read().decode("utf8")


def maker(repo):
    return repo.split("/")[0].lower()


def base_models(tags):
    """Tags look like base_model:quantized:Qwen/Qwen3-0.6B or base_model:Qwen/Qwen3-0.6B."""
    return {hit.group(1) for tag in tags if (hit := re.match(r"base_model:(?:\w+:)?([^:/]+/[^:]+)$", tag))}


if __name__ == "__main__":
    repos = json.loads(fetch(API))
    total = int(re.search(r'numTotalItems(?:"|&quot;):(\d+)', fetch(PAGE)).group(1))
    same = [m for m in repos if any(maker(b) == maker(m["id"]) for b in base_models(m["tags"]))]
    other = [m for m in repos if base_models(m["tags"]) and m not in same]
    found = {"when": time.strftime("%Y-%m-%d"), "all_gguf_models": total, "repos": len(repos), "by_someone_else": len(other), "by_the_maker": len(same),
             "not_stated": len(repos) - len(other) - len(same), "downloads_30_days": sum(m["downloads"] for m in repos),
             "downloads_by_someone_else": sum(m["downloads"] for m in other)}
    OUT.write_text(json.dumps(found, indent=1), encoding="utf8")
    print(found)
