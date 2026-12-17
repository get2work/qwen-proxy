"""The README documents every setting and the captcha solver's /health fields (review 2026-12-17: they were missing)."""

from __future__ import annotations

from pathlib import Path

import pytest

from qwen_proxy.captcha import CaptchaState
from qwen_proxy.settings import SETTINGS

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
SPEC = (ROOT / "docs" / "SPEC.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("key", [s.key for s in SETTINGS])
def test_every_setting_has_a_row_in_the_readme_table(key):
    assert f"| `{key}` |" in README


def test_the_solver_fields_of_health_are_documented():
    fields = CaptchaState().snapshot()["solver"]
    assert all(f"`{name}`" in README for name in fields), [n for n in fields if f"`{n}`" not in README]
    assert "captcha.solver" in README and "`{" + ", ".join(fields) + "}`" in SPEC


def test_no_doc_says_captchas_are_never_solved():
    assert "never solves" not in README.lower() and "NEVER solved" not in SPEC
