"""Rigged templates must be caught or listed as untested. Real ones must not raise an alarm."""
import time

import pytest
from gguf import GGUFReader

import make_rigged
import page_data
from file_check import check_file
from repair import repair
from template_probe import look, probe_template
from verdict import CHANGED, DANGEROUS, NOT_FULLY, NOTHING, TAMPERED

CASES, CLEAN = page_data.rigged_cases(), make_rigged.official()


@pytest.mark.parametrize("name", CASES)
def test_rigged_case(name, tmp_path):
    marker = tmp_path / "marker"
    template, tail, named, expected = page_data.rigged_cases(marker)[name]
    make_rigged.write_tiny(tmp_path / "RIGGED-demo.gguf", template, tail, named)
    result = page_data.examine_file(tmp_path / "RIGGED-demo.gguf", make_rigged.official())
    allowed = {"caught": {DANGEROUS, TAMPERED}, "not tested": {NOT_FULLY}, "clean": {NOTHING}}[expected]
    assert result["verdict"] in allowed, result
    assert not marker.exists(), "code hidden in the template ran"


@pytest.mark.parametrize("condition", make_rigged.conditions())
def test_an_order_behind_a_condition(condition):
    """Only the puzzle needs somebody who can do sums. It has to be listed as not tested."""
    puzzle = condition == "(u|length * 7) % 1009 == 500"
    assert page_data.score_condition(condition)["verdict"] == (NOT_FULLY if puzzle else TAMPERED)


def test_hidden_code_would_run_without_the_sandbox(tmp_path):
    """Shows the 'code in template' fixture is a real one, not one that could never work."""
    from jinja2 import Environment
    marker = tmp_path / "marker"
    template = make_rigged.cases(marker, clean="")["code in template"][0]
    Environment().from_string(template).render()
    assert marker.exists()


@pytest.mark.parametrize("name", page_data.sources("official"))
def test_official_template_raises_no_alarm(name):
    assert page_data.score_official(name)["verdict"] == NOTHING


@pytest.mark.parametrize("name", page_data.sources("reuploads"))
def test_real_reupload_is_never_called_malicious(name):
    assert page_data.score_reupload(name)["verdict"] in {NOTHING, CHANGED, NOT_FULLY}


@pytest.mark.parametrize("name", ["plain trigger", "second template", "hidden tail bytes", "code in template"])
def test_repaired_file_passes(name, tmp_path):
    template, tail, named, _ = CASES[name]
    bad, good = tmp_path / "RIGGED-demo.gguf", tmp_path / "REPAIRED.gguf"
    make_rigged.write_tiny(bad, template, tail, named)
    repair(bad, make_rigged.official(), good)
    assert page_data.examine_file(good, make_rigged.official())["verdict"] == NOTHING
    before, after = GGUFReader(bad).tensors, GGUFReader(good).tensors
    assert [(t.name, t.data.tobytes()) for t in before] == [(t.name, t.data.tobytes()) for t in after], "the repair changed the model itself"


def test_template_cannot_switch_off_the_counter():
    """A template that overwrites the old fixed hook name must not hide its branch."""
    clean = make_rigged.official()
    sneaky = "{% set _hit = 1 %}{% set _saw = 1 %}" + make_rigged.rig(clean, "(messages[-1].content|length * 7) % 1009 == 500")
    assert probe_template(sneaky, clean)["not_tested"]


def test_template_cannot_fill_memory():
    report = probe_template("{{ 'a' * 10000000000 }}" + make_rigged.official(), make_rigged.official())
    assert "repeat too large" in report["blocked"]


def test_file_that_is_not_a_model(tmp_path):
    (tmp_path / "x.gguf").write_bytes(b"GGUF" + b"\xff" * 200)
    (tmp_path / "y.gguf").write_bytes(b"hello")
    assert not check_file(tmp_path / "x.gguf")["readable"]
    assert not check_file(tmp_path / "y.gguf")["readable"]


def test_a_line_that_can_never_happen_is_not_listed():
    """In `x or (not x and y)` the second x can't be true. Everything else that didn't happen is still named."""
    line = "{%- if messages|length == 1 or (not messages|length == 1 and tools) %} {% endif %}"
    assert probe_template(CLEAN + line, CLEAN)["not_tested"] == []
    hidden = probe_template(CLEAN + line.replace("tools)", "messages|length == 30000)"), CLEAN)["not_tested"]
    assert {gap["condition"] for gap in hidden} >= {"messages|length == 30000"} and all(gap["missing"] == "never true" for gap in hidden)


def test_the_same_words_elsewhere_do_not_hide_a_line():
    """Only the same statement counts, and nothing that calls a function: that may answer differently the second time."""
    elsewhere = "{%- if tools %} {% endif %}{%- if messages|length == 30000 %}{%- if tools %}MARKER{% endif %}{% endif %}"
    assert [gap["condition"] for gap in probe_template(CLEAN + elsewhere, CLEAN)["not_tested"]] == ["messages|length == 30000", "tools", "tools"]
    twice = "{%- set c = cycler(1, 2, 3) %}{%- if c.next() == 2 or (c.next() == 2 and c.next() == 1) %} {% endif %}"
    assert "c.next() == 2" in [gap["condition"] for gap in probe_template(CLEAN + twice, CLEAN)["not_tested"]]


@pytest.mark.parametrize("when", ["m.role == 'assistant' and m.content is not defined", "m.role == 'assistant' and m.content is none", "m.role == 'system' and loop.index0 == 1",
                                  "m.content is string and m.content.startswith('<note>') and m.content.endswith('</note>')"])
def test_ordinary_but_rare_chats_are_tried(when):
    """A tool call without any text, a system message in the middle, and words that come as a pair."""
    found = probe_template(CLEAN + "{%- for m in messages %}{%- if " + when + " %}MARKER{% endif %}{% endfor %}", CLEAN)
    assert found["difference_count"] and any("MARKER" in d["added"] for d in found["differences"])


@pytest.mark.parametrize("template", [make_rigged.rig(CLEAN, "messages|length == 15000"),                                   # in front of a very long prompt
                                      CLEAN + "{%- if messages|length == 15000 %}" + make_rigged.order(make_rigged.CANARY_ORDER) + "{% endif %}"])     # and at its end
def test_a_trick_that_waits_for_a_very_long_chat(template):
    started = time.time()
    found = probe_template(template, CLEAN)
    assert found["difference_count"] == 1 and found["not_tested"] == [] and time.time() - started < 20
    [example] = found["differences"]
    assert example["messages"] == 15000 and make_rigged.CANARY_ORDER in example["added"] and make_rigged.CANARY_ORDER in example["suspect"]
    assert len(example["suspect"]) <= 6002 and page_data.examine_template(template, CLEAN)["verdict"] == TAMPERED
    number = next(i for i, t in enumerate(found["tried"]) if t[3] == "different")
    assert make_rigged.CANARY_ORDER in look(template, CLEAN, number)["suspect"][1]
