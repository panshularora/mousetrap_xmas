"""Looking after a repo: what it finds in setup files, what it writes, and that only a yes posts it."""
import base64
import io
import json
import os
import tarfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import connectors
import github
import store
import watch
from verdict import CHANGED, NOT_FULLY, NOTHING

COMPOSE = """services:
  chat:
    image: ghcr.io/ggml-org/llama.cpp:server-cuda-b7000
    command: ["-hf", "unsloth/Qwen3-0.6B-GGUF:Q4_K_M", "--port", "8080"]
    # command: -hf old/Commented-out-GGUF
  server:
    image: lmsysorg/sglang:v0.5.15
    command: python -m sglang.launch_server --model-path Qwen/Qwen3-0.6B
"""
START = """#!/bin/sh
ollama run hf.co/bartowski/Llama-3.2-1B-Instruct-GGUF
llama-server --hf-repo ggml-org/Qwen3-0.6B-GGUF --hf-file Qwen3-0.6B-Q8_0.gguf
curl -LO https://huggingface.co/ggml-org/Qwen3-0.6B-GGUF/resolve/main/Qwen3-0.6B-Q8_0.gguf
hf download unsloth/gemma-3-270m-it-GGUF gemma-3-270m-it-Q8_0.gguf
hf download Qwen/Qwen3-0.6B
"""
FILES = {"docker-compose.yml": COMPOSE, "start.sh": START, "requirements.txt": "vllm==0.29.1\nsglang[all]==0.5.10rc0\n"}
NOTICES = [{"state": "published", "cve_id": "CVE-1", "ghsa_id": "GHSA-1", "severity": "medium", "summary": "a small one", "html_url": "https://github.com/x/1",
            "vulnerabilities": [{"vulnerable_version_range": ">= 0.4, < 0.6", "patched_versions": "0.6"}]},
           {"state": "published", "cve_id": None, "ghsa_id": "GHSA-2", "severity": "critical", "summary": "runs code from a model file", "html_url": "https://github.com/x/2",
            "vulnerabilities": [{"vulnerable_version_range": ">= 0.5.8, < 0.5.23", "patched_versions": "0.5.23"}]},
           {"state": "published", "cve_id": "CVE-3", "ghsa_id": "GHSA-3", "severity": "high", "summary": "old", "html_url": "https://github.com/x/3",
            "vulnerabilities": [{"vulnerable_version_range": "<= 0.5.2", "patched_versions": ""}]},
           {"state": "published", "cve_id": "CVE-4", "ghsa_id": "GHSA-4", "severity": "high", "summary": "unclear", "html_url": "https://github.com/x/4",
            "vulnerabilities": [{"vulnerable_version_range": "All versions before the fix", "patched_versions": None}]}]


# ---------------------------------------------------------------- reading

def test_it_finds_every_way_to_name_a_model():
    found = {(m["repo"], m["want"]): [(p["file"], p["line"]) for p in m["at"]] for m in watch.find_models(FILES)}
    assert found == {
        ("unsloth/Qwen3-0.6B-GGUF", "Q4_K_M"): [("docker-compose.yml", 4)],
        ("bartowski/Llama-3.2-1B-Instruct-GGUF", None): [("start.sh", 2)],
        ("ggml-org/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q8_0.gguf"): [("start.sh", 3), ("start.sh", 4)],
        ("unsloth/gemma-3-270m-it-GGUF", "gemma-3-270m-it-Q8_0.gguf"): [("start.sh", 5)],
        ("Qwen/Qwen3-0.6B", None): [("docker-compose.yml", 8), ("start.sh", 6)]}                       # not a GGUF file, so it comes last
    assert [m["repo"] for m in watch.find_models(FILES)][-1] == "Qwen/Qwen3-0.6B"
    assert [(e["engine"], e["version"]) for e in watch.find_engines(FILES)] == [("SGLang", "0.5.15"), ("SGLang", "0.5.10rc0"), ("vLLM", "0.29.1"), ("llama.cpp", "7000")]


@pytest.mark.parametrize("text", ["llama-server --hf-repo a/B-GGUF --hf-file b.gguf", "args:\n  - --hf-repo\n  - a/B-GGUF\n  - --hf-file\n  - b.gguf\n",
                                  "llama-server -hf a/B-GGUF \\\n  --hf-file b.gguf", 'command: ["--hf-repo","a/B-GGUF","--hf-file","b.gguf"]',
                                  "LLAMA_ARG_HF_REPO=a/B-GGUF\nLLAMA_ARG_HF_FILE=b.gguf"])
def test_a_file_name_belongs_to_the_model_before_it(text): assert [(m["repo"], m["want"]) for m in watch.find_models({"x": text})] == [("a/B-GGUF", "b.gguf")]


@pytest.mark.parametrize("text, want", [
    ('Llama.from_pretrained(\n    repo_id="a/B-GGUF",\n    filename="*q8_0.gguf",\n)', "*q8_0.gguf"), ("hf_hub_download('a/B-GGUF', 'b-Q4.gguf')", "b-Q4.gguf"),
    ('REPO = "a/B-GGUF"\nFILE = "b-Q5_K_M.gguf"', "b-Q5_K_M.gguf"), ("repo: a/B-GGUF\nfile: sub/b-00001-of-00002.gguf", "sub/b-00001-of-00002.gguf"),
    ('hf download a/B-GGUF --include "*Q4_K_M*"', "*Q4_K_M*"), ("MODEL_HF=a/B-GGUF:q4_k_m", "q4_k_m"), ('("a/B-GGUF", "4a7a08c0", "b-Q8_0.gguf")', "b-Q8_0.gguf"),
    ('"small": "a/B-GGUF",\n"big": "c/D-GGUF:x.gguf",', None), ("see https://huggingface.co/a/B-GGUF.", None), ("https://huggingface.co/a/B-GGUF/tree/main", None),
    ('REPO="${REPO:-a/B-GGUF}"', None), ('"${MODEL:-a/B-GGUF:UD-Q4_K_XL}"', "UD-Q4_K_XL"), ('curl "https://huggingface.co/a/B-GGUF/resolve/${REVISION}/b-Q8_0.gguf"', "b-Q8_0.gguf"),
    ('curl "https://huggingface.co/a/B-GGUF/resolve/main/$FILE"', None), ("text_to_text_model: a/B-GGUF/b-f16.gguf", "b-f16.gguf")])
def test_code_names_models_in_many_ways(text, want): assert [m["want"] for m in watch.find_models({"x.py": text}) if m["repo"] == "a/B-GGUF"] == [want]


@pytest.mark.parametrize("text", ["python scripts/convert_gguf.py", "./build/gguf", "models/b.gguf", "https://huggingface.co/datasets/a/b-gguf", "https://github.com/a/b-gguf", "# a/B-GGUF"])
def test_a_path_is_not_a_model(text): assert watch.find_models({"x.sh": text}) == []


def test_the_setup_file_is_named_first():
    """People look where the download happens, not in a file that repeats its name."""
    [model] = watch.find_models({"docker-compose.yml": "services:\n  command: --model a/B-GGUF", "src/runs.json": '{"line": "llama-server -hf a/B-GGUF"}'})
    assert [(p["file"], p["line"]) for p in model["at"]] == [("docker-compose.yml", 2), ("src/runs.json", 1)]


def test_a_name_with_and_without_its_file_is_one_model():
    [model] = watch.find_models({"a.py": 'NAME = "a/B-GGUF"', "b.py": 'NAME = "a/B-GGUF"\nFILE = "b.gguf"'})
    assert model["want"] == "b.gguf" and len(model["at"]) == 2


def test_only_names_that_hugging_face_knows_are_tested(monkeypatch):
    """A name in the code can be anything. A download that leads nowhere is worth telling, and so is everything left out."""
    def card(repo):
        if "gone" in repo: raise watch.CantTest("Hugging Face doesn't show this model (401).")
        return repo
    monkeypatch.setattr(watch, "card", card)
    monkeypatch.setattr(watch, "find_file", lambda info, want: {"repo": info, "file": "m.gguf"})
    links = watch.find_models({"x.sh": "hf download gone/A-GGUF\nx=gone/B-GGUF\n" + "\n".join(f"x=a/M{i}-GGUF" for i in range(6))})
    chosen, left, listed = watch.choose(links)
    assert [(m["repo"], m.get("why", "")[:12]) for m in chosen] == [("gone/A-GGUF", "Hugging Face"), ("a/M0-GGUF", ""), ("a/M1-GGUF", ""), ("a/M2-GGUF", "")]
    assert left == ["a/M3-GGUF", "a/M4-GGUF", "a/M5-GGUF"] and listed == 0


def test_a_name_in_a_list_waits_for_what_the_repo_really_runs(monkeypatch):
    """A .json file is often a list or a saved result. Its names are only tested when no setup file or code names a model."""
    monkeypatch.setattr(watch, "card", lambda repo: repo)
    monkeypatch.setattr(watch, "find_file", lambda info, want: {"repo": info, "file": "m.gguf"})
    runs, listed = {"compose.yml": "command: -hf a/Used-GGUF"}, {"data/all.json": '["a/Used-GGUF", "a/One-GGUF", "https://huggingface.co/a/Two-GGUF/resolve/main/two.gguf"]'}
    chosen, left, more = watch.choose(watch.find_models({**runs, **listed}))
    assert [m["repo"] for m in chosen] == ["a/Used-GGUF"] and left == [] and more == 2
    chosen, left, more = watch.choose(watch.find_models(listed))
    assert {m["repo"] for m in chosen} == {"a/Used-GGUF", "a/One-GGUF", "a/Two-GGUF"} and left == [] and more == 0
    assert [m["repo"] for m in watch.choose(watch.find_models({**runs, "package.json": '{"start": "llama-server -hf a/Started-GGUF"}'}))[0]] == ["a/Used-GGUF", "a/Started-GGUF"]
    told = [watch.write_issue([{**MODEL, "verdict": CHANGED, "reasons": ["r"], "not_tested": []}], [], (), n)[1] for n in (0, 1, 2)]
    assert "data files" not in told[0] and "1 more model is only named in data files" in told[1] and "2 more models are only named" in told[2]


@pytest.mark.parametrize("text, want", [
    ("MODEL=b-Q8_0.gguf\nURL=https://huggingface.co/a/B-GGUF/resolve/abc123/$MODEL", "b-Q8_0.gguf"),
    ("export REPO=a/B-GGUF\nFILE='b.gguf'\nhf download \"$REPO\" \"${FILE}\"", "b.gguf"),
    ("command: -hf ${MODEL:-a/B-GGUF:Q4_K_M}", "Q4_K_M"),
    ('REPO = "a/B-GGUF"\nFILE = "b.gguf"\nurl = f"https://huggingface.co/{REPO}/resolve/main/{FILE}"', "b.gguf"),
    ('const REPO = "a/B-GGUF";\nconst FILE = "b.gguf";\nfetch(`https://huggingface.co/${REPO}/resolve/main/${FILE}`)', "b.gguf")])
def test_simple_variables_are_followed(text, want): assert ("a/B-GGUF", want) in [(m["repo"], m["want"]) for m in watch.find_models({"x.sh": text})]


def test_a_line_is_named_once():
    """The link to a llama.cpp release has the version in it twice."""
    setup = {"room.sh": 'LLAMA=b13368\ncurl -O "https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA/llama-$LLAMA-bin-ubuntu-x64.tar.gz"'}
    assert watch.find_engines(setup) == [{"engine": "llama.cpp", "version": "13368", "at": [{"file": "room.sh", "line": 2}]}]


def test_a_variable_nobody_set_stays(): assert watch.filled_in("X=1\ncd $HOME/{x} ${Y} ${X}") == "X=1\ncd $HOME/{x} ${Y} 1"


@pytest.mark.parametrize("text", ["A=" + "x" * 190 + "\n" + "$A" * 90_000, "\n" * 190_000, "x" + " " * 190_000 + "y", "x=a" + " " * 190_000 + "b", "${a:-" * 38_000, "{" + "a" * 190_000,
                                  "$" * 190_000, "{a" * 95_000, "A=b\n" * 47_000, "A=" * 95_000, "export " * 27_000])
def test_a_hostile_file_costs_little_time_and_memory(text):
    begin = time.perf_counter()
    assert len(watch.filled_in(text)) < len(text) + 50_000 and time.perf_counter() - begin < 1


@pytest.mark.parametrize("version, wanted, answer", [
    ("0.5.7", ">= 0.5.8, < 0.5.23", False), ("0.5.8", ">= 0.5.8, < 0.5.23", True), ("0.5.22", ">= 0.5.8, < 0.5.23", True), ("0.5.23", ">= 0.5.8, < 0.5.23", False),
    ("0.5.10rc0", ">= 0.5.10rc0, < 0.5.23", True), ("0.2.71", ">=v0.2.30, <=v0.2.71", True), ("7000", "< b7437", True), ("8000", "< b7437", False),
    ("7000", "<= 55d4206c8", None), ("0.5", "All versions before patch", None), ("0.5", "", None), ("0.5", None, None), ("not a version", "< 1", None)])
def test_versions_are_compared_as_versions(version, wanted, answer): assert watch.inside(version, wanted) is answer


def test_known_problems_come_from_the_projects_own_notices(monkeypatch):
    monkeypatch.setattr(github, "security_notices", lambda repo: NOTICES if repo == "sgl-project/sglang" else [])
    hits, unclear = watch.problems("SGLang", "0.5.15")
    assert [(h["id"], h["fixed"]) for h in hits] == [("GHSA-2", "0.5.23"), ("CVE-1", "0.6")] and unclear == 1       # the worst first


# ---------------------------------------------------------------- writing

MODEL = {"repo": "someone/Model-GGUF", "want": None, "at": [{"file": "a.yml", "line": 3}], "commit": "c" * 40, "file": "m.gguf", "original": "maker/Model", "sha256": "f" * 64,
         "test": "t1", "again": True, "chats": 90, "different": 7, "seconds": 80, "fixed": NOTHING}
NASTY = "@everyone `code` ~~~\n# heading [click](http://collector.invalid) <img src=x>"


def test_nothing_wrong_means_no_issue():
    assert watch.write_issue([{**MODEL, "verdict": NOTHING, "reasons": [], "not_tested": []}], [{"engine": "SGLang", "version": "9", "at": MODEL["at"], "problems": []}]) is None


def test_text_from_a_model_stays_text():
    """A model or a repo can write what it wants. On GitHub it must not mention anyone, link anywhere or change the page."""
    model = {**MODEL, "repo": "some/GGUF", "verdict": CHANGED, "reasons": [NASTY], "not_tested": [NASTY, "", ""], "example": {"trusted": NASTY, "suspect": NASTY}}
    engine = {"engine": "SGLang", "version": "1", "at": [{"file": NASTY, "line": 1}], "problems": [{"id": "CVE-1", "severity": "high", "title": NASTY, "fixed": NASTY, "url": "https://github.com/x"}]}
    title, body = watch.write_issue([model], [engine])
    plain, inside = [], False
    for line in body.split("\n"):
        if line.startswith("~~~~~~"): inside = not inside
        elif not inside: plain.append("".join(part for i, part in enumerate(line.split("`")) if i % 2 == 0))
    assert not inside and "@" not in "\n".join(plain) and "collector" not in "\n".join(plain) and "<img" not in "\n".join(plain)
    assert "1 model differs from the original" in title and "**Changed**" in body


def test_the_issue_says_exactly_what_was_seen():
    """A template that stops is not "text the model reads", and an unfinished test is not a pass."""
    stops = {"trusted": "<|im_start|>user", "trusted_kind": "text", "suspect": "TypeError", "suspect_kind": "error"}
    model = {**MODEL, "verdict": CHANGED, "reasons": ["x"], "not_tested": ["a", "b"], "example": stops}
    _, body = watch.write_issue([model], [])
    assert "the chat template stops with an error (`TypeError`)." in body and "Nothing was found." in body
    _, body = watch.write_issue([{**model, "fixed": NOT_FULLY}], [])
    assert "one test could not be finished" in body and "Nothing was found." not in body


def test_a_long_chat_is_cut_to_the_lines_around_the_difference():
    rules, end = "\n".join(f"rule {i}" for i in range(40)), "\n".join(f"end {i}" for i in range(40))
    long = {"trusted": f"{rules}\nHello\n{end}", "suspect": f"{rules}\nHello\nSECRET ORDER\n{end}"}
    _, body = watch.write_issue([{**MODEL, "verdict": CHANGED, "reasons": ["x"], "not_tested": ["a", "b"], "example": long}], [])
    assert body.count("SECRET ORDER") == 1 and body.count("Hello") == 2 and "rule 39" in body and "end 0" in body
    assert "rule 5\n" not in body and "end 30" not in body and body.count("…") == 4


@pytest.mark.parametrize("one, two", [("a\nb", "a\nb"), ("", "x"), ("a", "a\na"), ("a\na\na", "a\na"), ("x\ny", "z\ny"), ("x\ny", "x\nz")])
def test_short_texts_are_never_cut(one, two): assert watch.around(one, two) == one and watch.around(two, one) == two


def test_an_example_with_text_on_both_sides_is_preferred():
    chats = [{"suspect": "TypeError", "suspect_kind": "error", "trusted": "a", "trusted_kind": "text"}, {"suspect": "b", "suspect_kind": "text", "trusted": "a", "trusted_kind": "text"}]
    result = {"seconds": 1, "repair": None, "first": {"verdict": CHANGED, "reasons": [], "not_tested": [], "report": {"probes": {"default": {"differences": chats}}}}}
    assert watch.summary(result)["example"]["suspect"] == "b" and watch.summary(result)["fixed"] is None


def test_a_big_model_gets_advice_instead_of_a_copy():
    """Of a model too big for the test room only the two ends are fetched, so there is nothing to build a fixed copy from."""
    big = {**MODEL, "verdict": CHANGED, "reasons": ["it differs"], "fixed": None, "part": "ends", "not_tested": ["The model is 35.2 GB.", "x", "y"]}
    assert "--chat-template-file" in watch.write_issue([big], [])[1] and "gives for the whole file" in watch.write_report(big)["body"]
    alone = {**big, "original": None, "not_tested": ["The chat template had no original to compare with.", "x", "y"], "example": {"trusted": "a", "suspect": "a b", "alone": True}}
    body = watch.write_issue([alone], [])[1]
    assert "--chat-template-file" not in body and "In an ordinary chat" in body and "came out different from" not in body


def test_an_official_template_alone_is_no_news_but_it_is_listed():
    plain = {**MODEL, "repo": "maker/Model", "file": "chat_template.jinja", "verdict": NOT_FULLY, "reasons": [], "part": "template", "fixed": None, "not_tested": ["x", "a", "b"]}
    assert watch.write_issue([plain], []) is None
    _, body = watch.write_issue([plain, {**MODEL, "verdict": CHANGED, "reasons": ["x"], "not_tested": ["a", "b"]}], [], ["a/Left-GGUF"])
    assert "only its chat template was tested" in body and "## Not fully tested" not in body and "`a/Left-GGUF`" in body


@pytest.mark.parametrize("original, key, says", [
    (None, None, ""), ({"name": "a/M", "template": None}, "remarks", "no chat template"), ({"name": "a/M", "template": "t", "downloads": 12, "same_account": False}, "unsure", "only 12 downloads"),
    ({"name": "a/M", "template": "t", "downloads": 90_000, "same_account": True}, "remarks", "same account"), ({"name": "a/M", "template": "t", "downloads": 90_000, "same_account": False}, None, "")])
def test_an_original_nobody_knows_proves_little(original, key, says):
    found = watch.doubts(original)
    assert list(found) == [key] * bool(key) and says in str(found)


def test_a_model_that_could_not_be_tested_is_named():
    title, body = watch.write_issue([{"repo": "a/b-GGUF", "want": None, "at": MODEL["at"], "verdict": NOT_FULLY, "why": "The file is 40.0 GB."}], [])
    assert "could not be fully tested" in title and "40.0 GB" in body


@pytest.mark.parametrize("text, repo, want", [
    ("https://huggingface.co/unsloth/Qwen3-0.6B-GGUF", "unsloth/Qwen3-0.6B-GGUF", None), (" hf.co/unsloth/Qwen3-0.6B-GGUF:Q8_0 ", "unsloth/Qwen3-0.6B-GGUF", "Q8_0"),
    ("https://huggingface.co/unsloth/Qwen3-0.6B-GGUF/", "unsloth/Qwen3-0.6B-GGUF", None), ("https://huggingface.co/a/B-GGUF/tree/main", "a/B-GGUF", None),
    ("https://huggingface.co/a/B-GGUF/blob/main/sub/b-Q8_0.gguf?download=true", "a/B-GGUF", "sub/b-Q8_0.gguf"), ("https://huggingface.co/a/B-GGUF/resolve/main/b.gguf", "a/B-GGUF", "b.gguf"),
    ("https://huggingface.co/a/B-GGUF?show_file_info=sub%2Fb.gguf", "a/B-GGUF", "sub/b.gguf"), ("a/B-GGUF/b-f16.gguf", "a/B-GGUF", "b-f16.gguf"), ("https://huggingface.co/a/B/discussions/3", "a/B", None),
    ("ollama run hf.co/a/B-GGUF:Q4_K_M", "a/B-GGUF", "Q4_K_M"), ("llama-server -hf a/B-GGUF", "a/B-GGUF", None), ("hf download a/B-GGUF b.gguf", "a/B-GGUF", "b.gguf")])
def test_a_pasted_link_names_one_model(text, repo, want): assert watch.pasted_model(text) == {"repo": repo, "want": want, "at": [], "rank": 0}


def test_a_name_alone_is_a_model_when_it_says_so_or_when_only_models_are_asked_for():
    assert watch.pasted_model("unsloth/Qwen3-0.6B-GGUF:Q8_0")["want"] == "Q8_0" and watch.pasted_model("me/app") is None
    assert watch.pasted_model("Qwen/Qwen3-0.6B", any_name=True)["repo"] == "Qwen/Qwen3-0.6B" and watch.pasted_model("https://github.com/me/app", any_name=True) is None


@pytest.mark.parametrize("text", ["me/app", "https://github.com/me/app", "https://huggingface.co/unsloth", "https://huggingface.co/datasets/a/b", "https://huggingface.co/spaces/a", "https://evil.invalid/huggingface.co/a/b", "rm -rf /", "what is a/b?",
                                  "https://huggingface.co.evil.invalid/a/b", "https://huggingface.co/a/../b", "https://huggingface.co/a/b c", ""])
def test_anything_else_is_not_a_model_link(text): assert watch.pasted_model(text) is None


def test_the_report_on_one_model_has_both_fingerprints_and_the_gaps():
    model = {**MODEL, "verdict": CHANGED, "reasons": ["it differs"], "not_tested": ["one line", "the weights"], "fixed_sha256": "e" * 64}
    paper = watch.write_report(model)
    assert paper["title"] == "Changed: someone/Model-GGUF"
    for part in ("f" * 64, "e" * 64, "it differs", "7 of 90 test chats", "## What wasn't tested", "- `one line`", "- `the weights`", "not the same as safe"): assert part in paper["body"], part
    clean = watch.write_report({**model, "verdict": NOTHING, "reasons": [], "fixed": None, "fixed_sha256": None, "different": 0})["body"]
    assert "None of 90 test chats" in clean and "The fixed copy" not in clean and "the weights" in clean
    refused = watch.write_report({"repo": "a/b-GGUF", "want": None, "at": [], "verdict": NOT_FULLY, "why": "The file is 40.0 GB."})
    assert refused["title"] == "Not fully tested: a/b-GGUF" and "40.0 GB" in refused["body"]


# ---------------------------------------------------------------- the whole check, and the owner's answer

@pytest.fixture
def world(tmp_path, monkeypatch):
    """A repo, a model on Hugging Face and a GitHub that writes down what is posted."""
    posted, tests = [], []
    monkeypatch.setattr(store, "FILE", tmp_path / "test.db")
    monkeypatch.setattr(github, "setup_files", lambda repo: {"commit": "a" * 40, "public": True, "files": {"docker-compose.yml": COMPOSE}, "read": 9, "cut": False, "connector": True})
    monkeypatch.setattr(github, "security_notices", lambda repo: NOTICES if "sglang" in repo else [])
    monkeypatch.setattr(github, "connector", lambda: "http://gateway")
    monkeypatch.setattr(watch, "card", lambda repo: repo)
    monkeypatch.setattr(watch, "find_file", lambda info, want: {k: MODEL[k] for k in ("commit", "file", "sha256")} | {"repo": info, "size": 5, "total": 5, "files": 1, "part": None, "downloads": 1}
                        if "GGUF" in info else pytest.fail(info) if want else no_file(info))
    monkeypatch.setattr(watch, "find_original", lambda info: {"name": "maker/Model", "commit": "c", "template": "template", "downloads": 5000, "same_account": False})
    monkeypatch.setattr(watch, "download", lambda model, to: to.write_bytes(b"model") and to)

    def no_file(info): raise watch.CantTest("There is no GGUF file and no chat template in there.")

    def check_model(file, original, on_event, out, room, keep, part, doubts):
        tests.append(file.name)
        on_event({"t": 0, "round": 1, "step": "file", "state": "start", "data": {}})
        found = {"verdict": CHANGED, "reasons": ["The chat template differs."], "not_tested": ["a", "b"], "report": {"probes": {"default": {"probes": 90, "difference_count": 7}}}}
        return {"first": found, "repair": None, "seconds": 5, "events": [], "model": file.name}

    monkeypatch.setattr(watch, "check_model", check_model)

    def post(repo, title, body, number=None):
        posted.append((repo, title, number))
        return number or 12, f"https://github.com/{repo}/issues/{number or 12}"

    monkeypatch.setattr(github, "post_issue", post)
    return posted, tests


def test_only_a_yes_posts_the_issue_and_only_once(world):
    posted, _ = world
    first = watch.check_and_remember("me/app")
    assert first["state"] == "draft" and not posted
    assert [e["step"] for e in first["events"] if e["state"] == "done"] == ["read", "find", "test", "engines", "write"]
    assert watch.answer(first["id"], True) == "https://github.com/me/app/issues/12" and len(posted) == 1
    for word in (True, False):
        with pytest.raises(github.Refused): watch.answer(first["id"], word)
    with pytest.raises(github.Refused): watch.answer("nope", True)
    assert len(posted) == 1


def test_a_no_posts_nothing_and_it_does_not_ask_the_same_again(world):
    posted, tests = world
    first = watch.check_and_remember("me/app")
    assert watch.answer(first["id"], False) is None and not posted
    again = watch.check_and_remember("me/app")
    assert again["state"] == "no" and not posted
    assert tests == ["m.gguf"] and again["tested"][0]["again"] is False, "the same file was tested twice"


def test_only_the_newest_draft_can_be_answered(world):
    posted, _ = world
    first, second = watch.check_and_remember("me/app"), watch.check_and_remember("me/app")
    assert [store.check(c["id"])["state"] for c in (first, second)] == ["old", "draft"]
    with pytest.raises(github.Refused, match="newer check"): watch.answer(first["id"], True)
    assert not posted and watch.answer(second["id"], True) and len(posted) == 1


def test_after_a_yes_the_same_result_keeps_the_link_and_does_not_ask_again(world):
    posted, _ = world
    url = watch.answer(watch.check_and_remember("me/app")["id"], True)
    for _ in range(3): watch.check_and_remember("me/app")
    assert [(c["state"], c["url"], c["issue"]) for c in store.checks("me/app")] == [("same", url, 12)] * 3 + [("posted", url, 12)] and len(posted) == 1


def test_a_night_when_every_ai_was_busy_does_not_count_as_tested(world, monkeypatch):
    _, tests = world
    without_notes, nights = watch.check_model, [{"problem": "The AIs were all busy."}, {"chats": []}]
    monkeypatch.setattr(watch.ideas, "available", lambda: True)
    monkeypatch.setattr(watch, "check_model", lambda *a, **k: {**without_notes(*a, **k), "events": [{"t": 1, "step": "probe", "state": "note", "data": nights.pop(0)}]})
    for _ in range(3): watch.check_and_remember("me/app")
    assert len(tests) == 2, "busy the first night, tested again the second, remembered the third"


def test_the_owner_can_get_the_fixed_copy_and_only_the_last_few_stay(world, tmp_path, monkeypatch):
    def check_model(file, original, on_event, out, room, **_):
        (Path(out) / "REPAIRED-m.gguf").write_bytes(b"fixed")
        found = {"verdict": CHANGED, "reasons": [], "not_tested": [], "report": {}}
        return {"first": found, "repair": {"offered": True, "file": "REPAIRED-m.gguf", "second": {"verdict": NOTHING}}, "seconds": 5, "events": [], "model": file.name}

    monkeypatch.setattr(watch, "check_model", check_model)
    done = watch.check_and_remember("me/app")["tested"][0]
    assert store.fixed_copy(done["test"]).read_bytes() == b"fixed" and done["fixed"] == NOTHING
    for bad in (None, "../test", "nope", "0" * 12): assert store.fixed_copy(bad) is None
    os.utime(store.fixed_copy(done["test"]), (1_000_000_000,) * 2)
    for i in range(4):
        (tmp_path / "copy.gguf").write_bytes(b"x")
        os.utime(tmp_path / "copy.gguf", (1_000_000_001 + i,) * 2)
        store.keep_copy(f"{i:012x}", tmp_path / "copy.gguf")
    assert [bool(store.fixed_copy(i)) for i in (done["test"], f"{0:012x}", f"{3:012x}")] == [False, False, True]


def test_a_later_issue_updates_the_first_one(world, monkeypatch):
    posted, _ = world
    watch.answer(watch.check_and_remember("me/app")["id"], True)
    monkeypatch.setattr(github, "security_notices", lambda repo: [])            # something changed, so the text is new
    watch.answer(watch.check_and_remember("me/app")["id"], True)
    assert [number for _, _, number in posted] == [None, 12]


# ---------------------------------------------------------------- the connector

@pytest.fixture
def gateway(monkeypatch):
    """A stand-in for Fly's gateway: it lists one connector and answers for GitHub."""
    calls = []

    class Gateway(BaseHTTPRequestHandler):
        def log_message(self, *_): pass

        def answer(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            calls.append((self.command, self.path, dict(self.headers), json.loads(body) if body else None))
            status, data = (404, {"message": "Not Found"}) if self.path.endswith("/issues/9") else (200, {"number": 7, "state": "open", "html_url": "https://github.com/me/app/issues/7"})
            if self.path.startswith("/github/repos/other/"): status, data = 403, {"error": "forbidden", "message": "endpoint not allowed"}
            if self.path == "/list": data = {"connections": [{"provider": "box", "gateway_base_url": "http://box"}, {"provider": "github", "gateway_base_url": f"http://127.0.0.1:{self.server.server_port}/github"}]}
            text = json.dumps(data).encode()
            self.send_response(status); self.send_header("Content-Length", str(len(text))); self.end_headers(); self.wfile.write(text)

        do_GET = do_POST = do_PATCH = answer

    door = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
    threading.Thread(target=door.serve_forever, daemon=True).start()
    monkeypatch.setattr(connectors, "GATEWAY", f"http://127.0.0.1:{door.server_port}/list")
    yield calls
    door.shutdown()


def test_the_connector_is_used_and_no_key_is_sent(gateway):
    assert github.post_issue("me/app", "title", "body") == (7, "https://github.com/me/app/issues/7")
    assert github.post_issue("me/app", "title", "new", number=7)[0] == 7                         # still open: updated
    assert github.post_issue("me/app", "title", "new", number=9)[0] == 7                         # deleted: a new one
    real = [(method, path) for method, path, _, _ in gateway if path != "/list"]
    assert real == [("POST", "/github/repos/me/app/issues"), ("GET", "/github/repos/me/app/issues/7"), ("PATCH", "/github/repos/me/app/issues/7"),
                    ("GET", "/github/repos/me/app/issues/9"), ("POST", "/github/repos/me/app/issues")]
    assert not [h for _, _, headers, _ in gateway for h in headers if h.lower() in ("authorization", "cookie", "x-api-key")]


def test_a_repo_that_cannot_be_found_is_explained(gateway, monkeypatch):
    def nothing(request, timeout): raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, io.BytesIO())
    monkeypatch.setattr(github, "opens", lambda path: False)
    monkeypatch.setattr(github, "connector", lambda: "http://gateway")
    monkeypatch.setattr(urllib.request, "urlopen", nothing)
    with pytest.raises(github.Refused, match="can't find me/app.*the connector has to be allowed.*paste its link"): github.setup_files("me/app")
    with pytest.raises(github.Refused, match="can't find me/app.*repo is public. If you meant a model"): github.setup_files("me/app", visitor=True)


def test_a_repo_the_connector_may_not_open_can_be_read_but_not_written(gateway, monkeypatch):
    """Fly lets the connector open the owner's repo only. What is public can still be read, without a key."""
    monkeypatch.setattr(github, "PUBLIC", connectors.GATEWAY.replace("/list", "/public"))
    assert github.opens("/repos/me/app") and not github.opens("/repos/other/app")
    gateway.clear()
    assert github.call("/repos/other/app")["number"] == 7
    assert [path for _, path, _, _ in gateway if path != "/list"] == ["/github/repos/other/app", "/public/repos/other/app"]
    gateway.clear()
    with pytest.raises(github.Refused, match="403 .endpoint not allowed. to POST"): github.post_issue("other/app", "title", "body")
    assert [(method, path) for method, path, _, _ in gateway if path != "/list"] == [("POST", "/github/repos/other/app/issues")]


def packed(files):
    """What GitHub sends when someone downloads a whole repo."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": "c" * 40}) as tar:
        for name, text in files.items():
            item = tarfile.TarInfo(f"me-app-abc/{name}")
            item.size = len(text)
            tar.addfile(item, io.BytesIO(text.encode()))
        link = tarfile.TarInfo("me-app-abc/link.sh")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        tar.addfile(link)
    return out.getvalue()


def test_a_public_repo_is_read_in_one_go(monkeypatch, tmp_path):
    """Setup files first, then the code that names a model. No tests, no documents, nothing huge, and nothing on the disk."""
    files = {"src/app.py": "REPO = 'a/B-GGUF'", "src/other.py": "print(1)", "README.md": "a/C-GGUF", "tests/test_app.py": "a/D-GGUF", "web/app.test.ts": "a/E-GGUF",
             "deploy/run.sh": "echo", "compose.yaml": "x", "data.json": "gguf" * 60_000, "../../evil.sh": "llama-server -hf a/F-GGUF"}
    monkeypatch.setattr(github, "opens", lambda path: False)
    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: io.BytesIO(packed(files)))
    monkeypatch.chdir(tmp_path)
    found = github.setup_files("me/app")
    assert list(found["files"]) == ["compose.yaml", "deploy/run.sh", "../../evil.sh", "src/app.py"] and found["read"] == 5 and not found["cut"] and found["commit"] == "c" * 40 and found["public"]
    assert not list(tmp_path.iterdir())


def test_a_visitor_never_reads_through_the_connector(monkeypatch):
    """Our connector may open the owner's repo, maybe a private one. Whoever visits the page only gets what anyone can download."""
    monkeypatch.setattr(github, "send", lambda *a, **k: pytest.fail("a visitor's repo went through the GitHub API"))
    monkeypatch.setattr(github, "call", lambda *a, **k: pytest.fail("a visitor's repo went through the connector"))
    asked = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: asked.append(request) or io.BytesIO(packed({"run.sh": "x"})))
    assert github.setup_files("me/app", visitor=True)["connector"] is False
    assert [r.full_url for r in asked] == ["https://codeload.github.com/me/app/tar.gz/HEAD"] and "Authorization" not in asked[0].headers
    monkeypatch.setattr(github, "VISITOR", (0, 20))
    assert github.setup_files("me/app", visitor=True)["cut"]                                     # a huge repo is not read to its end


@pytest.mark.parametrize("text, repo", [("https://github.com/me/app", "me/app"), ("github.com/me/app.git", "me/app"), ("http://www.github.com/me/my.app/tree/main/x", "me/my.app"), ("git@github.com:me/app.git", "me/app"),
                                        (" https://github.com/me/app/blob/main/a.yml#L3 ", "me/app"), ("https://github.com/me/app?tab=readme", "me/app"), ("https://github.com/me", None), ("me/app", None),
                                        ("https://github.com.evil.invalid/me/app", None), ("https://evil.invalid/github.com/me/app", None), ("https://huggingface.co/a/b", None)])
def test_a_link_to_github_names_one_repo(text, repo): assert github.named(text) == repo


def test_what_a_repo_uses(monkeypatch):
    """A visitor gets a list to choose from. A name that only looks like a model isn't on it, one that is missing says why."""
    files = {"compose.yaml": COMPOSE, "src/app.py": "A = 'a/Small-GGUF'\nB = 'not/real-gguf'\nC = from_pretrained('a/Plain')", "b.sh": "llama-server -hf gone/Model-GGUF\nllama-server -hf a/Small-GGUF"}
    monkeypatch.setattr(github, "setup_files", lambda repo, visitor: {"commit": "a" * 40, "public": True, "files": files, "read": 9, "cut": False, "connector": False})
    def pin(link): return {**link, "why": "Hugging Face doesn't show this model (404)."} if link["repo"] in ("not/real-gguf", "gone/Model-GGUF") else {**link, "file": "m.gguf", "total": 5, "part": None}
    monkeypatch.setattr(watch, "pin", pin)
    monkeypatch.setattr(watch, "problems", lambda engine, version: ([{"severity": "high"}, {"severity": "low"}], 0))
    watch.known_problems.cache_clear()
    found = watch.look_at("me/app")
    names = [m["repo"] for m in found["models"]]
    assert {"a/Small-GGUF", "a/Plain", "gone/Model-GGUF"} <= set(names) and "not/real-gguf" not in names and len(names) == len(set(names)) and found["more"] == 0
    assert next(m for m in found["models"] if m["repo"] == "gone/Model-GGUF")["why"] and len(next(m for m in found["models"] if m["repo"] == "a/Small-GGUF")["at"]) == 2
    assert found["engines"] and found["engines"][0]["problems"] == ["high", "low"]
    monkeypatch.setattr(watch, "problems", lambda engine, version: (_ for _ in ()).throw(github.Refused("busy")))
    watch.known_problems.cache_clear()
    assert watch.look_at("me/app")["engines"][0]["problems"] is None


def test_through_the_connector_each_file_is_a_call(monkeypatch):
    tree = [{"type": "blob", "path": p, "sha": p, "size": 5} for p in ("a.py", "compose.yaml", "docs/b.sh", "README.md")] + [{"type": "tree", "path": "docs", "sha": "x"}]
    asked = []

    def call(path):
        asked.append(path)
        if "/git/trees/" in path: return {"tree": tree}
        return {"content": base64.b64encode(b"vllm").decode(), "default_branch": "main", "private": False, "sha": "c" * 40}
    monkeypatch.setattr(github, "call", call)
    monkeypatch.setattr(github, "opens", lambda path: True)
    found = github.setup_files("me/app")
    assert list(found["files"]) == ["compose.yaml", "docs/b.sh", "a.py"] and len([p for p in asked if "/git/blobs/" in p]) == 3


def test_without_a_connector_nothing_can_be_posted(monkeypatch):
    monkeypatch.setattr(connectors, "GATEWAY", "http://127.0.0.1:9/list")
    assert github.connector() is None
    with pytest.raises(github.Refused, match="no GitHub connector"): github.post_issue("me/app", "title", "body")
    for name in ("me/app/../../user", "../app", "me/.."):
        with pytest.raises(github.Refused, match="Expected a name"): github.setup_files(name)


def test_a_pasted_model_gets_a_report_and_nothing_to_post(world):
    posted, tests = world
    heard = []
    check = watch.check_link(watch.pasted_model("https://huggingface.co/unsloth/Qwen3-0.6B-GGUF:Q4_K_M"), heard.append)
    assert check["state"] == "link" and check["issue"] is None and check["paper"]["title"] == "Changed: unsloth/Qwen3-0.6B-GGUF" and len(tests) == 1
    assert [e["state"] for e in heard if e["step"] == "test"][::len(heard) - 1] == ["start", "done"]
    assert not store.check(check["id"])["public"] and not posted
    with pytest.raises(github.Refused): watch.answer(check["id"], True)                        # there is no issue in it
    again = watch.check_link(watch.pasted_model("hf.co/unsloth/Qwen3-0.6B-GGUF:Q4_K_M"))
    assert again["tested"][0]["again"] is False and len(tests) == 1                            # the same file isn't tested twice
