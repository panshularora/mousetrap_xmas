import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "cleanroom"), str(ROOT / "fixtures"), str(ROOT / "main")]


@pytest.fixture(autouse=True)
def no_hurry(monkeypatch):
    """A slow computer must not change a result. test_the_time_limit_is_told looks at the limit itself."""
    import template_probe
    monkeypatch.setattr(template_probe, "MAX_SECONDS", 600)


@pytest.fixture(autouse=True)
def no_ai(monkeypatch):
    """No test asks a real AI. tests/test_ideas.py brings a stand-in."""
    import ideas
    monkeypatch.setattr(ideas, "available", lambda: False)
