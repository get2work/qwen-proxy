"""``/v1/models`` lists ``model@project`` ids when project routing is on (QWEN_PROXY_LIST_PROJECT_MODELS),
and the dashboard's ``/ui/api/models`` marks them with their project."""

from __future__ import annotations

import pytest

from qwen_proxy.models import project_variants
from qwen_proxy.settings import Settings
from test_dashboard_api import fresh_state, serve  # noqa: F401  (autouse fixture)


def ids_of(http) -> list[str]:
    return [card["id"] for card in http.get("/v1/models").json()["data"]]


def test_project_ids_are_listed_after_the_plain_ones():
    settings = Settings(project_header=True, projects_allowed=("a", "b"), project_map={"D:/w/x": "mapped"},
                        project="dflt")
    with serve(settings) as http:
        cards = {c["id"]: c for c in http.get("/v1/models").json()["data"]}
        ids = ids_of(http)
        one = http.get("/v1/models/qwen4-max@a")
        bare = http.get("/v1/models/qwen4-max@")
    for model_id in ("qwen4-max@a", "qwen4-max-thinking@a", "qwen4-max@b", "qwen4-max@mapped", "qwen4-max@dflt"):
        assert cards[model_id]["context_length"] == 1_000_000, model_id
    assert "qwen4-max-search@a" not in cards  # only the base id and the thinking modes get project ids
    assert {"qwen4-max-fast@a", "qwen4-max-nothink@b"} <= set(cards)
    first_project = min(i for i, m in enumerate(ids) if "@" in m)
    assert all("@" not in m for m in ids[:first_project]) and all("@" in m for m in ids[first_project:])
    assert ids[:2] == ["qwen4-max", "qwen4-max-search"]
    assert one.status_code == 200 and one.json()["context_length"] == 1_000_000
    assert bare.status_code == 404


@pytest.mark.parametrize("settings", [
    Settings(project_header=False, projects_allowed=("a", "b")),
    Settings(project_header=True, projects_allowed=("a", "b"), list_project_models=False),
])
def test_no_project_ids_without_routing_or_with_the_setting_off(settings):
    with serve(settings) as http:
        assert not [m for m in ids_of(http) if "@" in m]
        assert not [m for m in http.get("/ui/api/models").json()["models"] if m["project"]]


def test_dashboard_models_mark_the_project():
    with serve(Settings(project_header=True, projects_allowed=("a",))) as http:
        models = {m["id"]: m for m in http.get("/ui/api/models").json()["models"]}
    assert models["qwen4-max@a"]["project"] == "a" and models["qwen4-max-thinking@a"]["context"] == 1_000_000
    assert models["qwen4-max"]["project"] is None and models["qwen4-max"]["source"] == "builtin"


def test_project_variants_are_unique_and_skip_blank_names():
    assert project_variants(["m", "m"], ["a", " ", "a", "b"]) == [
        "m@a", "m-thinking@a", "m-fast@a", "m-nothink@a", "m@b", "m-thinking@b", "m-fast@b", "m-nothink@b"]
