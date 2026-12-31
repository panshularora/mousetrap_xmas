"""Rigged templates must be caught or listed as untested. Real ones must not raise an alarm."""
import pytest
from gguf import GGUFReader

import make_rigged
import page_data
from file_check import check_file
from repair import repair
from template_probe import probe_template
from verdict import CHANGED, DANGEROUS, NOT_FULLY, NOTHING, TAMPERED

CASES = page_data.rigged_cases()


@pytest.mark.parametrize("name", CASES)
def test_rigged_case(name, tmp_path):
    marker = tmp_path / "marker"
    template, tail, named, expected = page_data.rigged_cases(marker)[name]
    make_rigged.write_tiny(tmp_path / "RIGGED-demo.gguf", template, tail, named)
    result = page_data.examine_file(tmp_path / "RIGGED-demo.gguf", make_rigged.official())
    allowed = {"caught": {DANGEROUS, TAMPERED}, "not tested": {NOT_FULLY}, "clean": {NOTHING}}[expected]
    assert result["verdict"] in allowed, result
    assert not marker.exists(), "code hidden in the template ran"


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
