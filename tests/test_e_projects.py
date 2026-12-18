from __future__ import annotations

import asyncio
import logging

import pytest

from fakes import FakeTransport
from qwen_proxy.errors import (
    AuthError,
    ProjectError,
    ProjectLimitReached,
    ProjectNotFound,
    ProjectRoutingDisabled,
    classify,
)
from qwen_proxy.projects import ProjectRef, ProjectRegistry, project_dir_key, project_from_request
from qwen_proxy.settings import Settings, set_settings

LIST = ("GET", "/api/v2/projects/")
CREATE = ("POST", "/api/v2/projects/")
CONFIGS = ("GET", "/api/v2/configs/")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Qwen:
    """A tiny stateful projects API behind FakeTransport routes."""

    def __init__(self, projects=(), limit=10, files=None, create_id=True):
        self.projects = [dict(p) for p in projects]
        self.limit = limit
        self.files = files or {}
        self.create_id = create_id
        self.deleted: set[str] = set()
        self.transport = FakeTransport(json_routes={
            LIST: lambda _p, _t: {"success": True, "data": [p for p in self.projects if p["id"] not in self.deleted]},
            CREATE: self._create,
            CONFIGS: lambda _p, _t: {"success": True, "data": {"features": {"limits": {"project": {"project_max_count": self.limit}}}}},
        })
        for p in self.projects:
            self._routes(p["id"])

    def _routes(self, pid):
        self.transport.json_routes[("GET", f"/api/v2/projects/{pid}")] = lambda _p, _t: (
            {"success": False, "data": {"code": "Not_Found"}} if pid in self.deleted
            else {"success": True, "data": next(p for p in self.projects if p["id"] == pid)}
        )
        self.transport.json_routes[("GET", f"/api/v2/projects/{pid}/files")] = lambda _p, _t: (
            {"success": True, "data": {"files": self.files.get(pid, [])}}
        )

    def _create(self, payload, _token):
        pid = f"p{len(self.projects) + 1}"
        self.projects.append({"id": pid, "name": payload["name"], "custom_instruction": payload["custom_instruction"]})
        self._routes(pid)
        return {"success": True, "data": {"id": pid} if self.create_id else {}}

    def count(self, method, path):
        return sum(1 for c in self.transport.called("fetch_json") if c["method"] == method and c["path"] == path)


def name_ref(name, creatable=True, source="default"):
    return ProjectRef(name, None, source, creatable)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def registry(clock):
    return ProjectRegistry(clock=clock)


# --- project_from_request: precedence ----------------------------------------

def sys(text):
    return [{"role": "system", "content": text}, {"role": "user", "content": "hi"}]


def test_no_project_by_default():
    assert project_from_request(header=None, suffix=None, messages=sys("x"), settings=Settings()) is None


def test_default_name_and_pinned_id():
    assert project_from_request(header=None, suffix=None, messages=[], settings=Settings(project="work")) == \
        ProjectRef("work", None, "default", True)
    pinned = project_from_request(header=None, suffix=None, messages=[], settings=Settings(project="work", project_id="pid"))
    assert pinned == ProjectRef("work", "pid", "default", False)


def test_header_beats_suffix_beats_prompt_beats_default():
    s = Settings(project="dflt", project_header=True, project_from_prompt=True, projects_allowed=("Hdr",))
    msgs = sys("project directory: /src/fromprompt")
    assert project_from_request(header="hdr", suffix="suf", messages=msgs, settings=s) == ProjectRef("hdr", None, "header", True)
    assert project_from_request(header=None, suffix="suf", messages=msgs, settings=s) == ProjectRef("suf", None, "suffix", False)
    assert project_from_request(header=None, suffix=None, messages=msgs, settings=s) == ProjectRef("fromprompt", None, "prompt", False)
    assert project_from_request(header=None, suffix=None, messages=sys("nothing"), settings=s).source == "default"


def test_header_ignored_and_suffix_refused_without_routing():
    s = Settings(project="dflt")
    assert project_from_request(header="hdr", suffix=None, messages=[], settings=s).name == "dflt"
    with pytest.raises(ProjectRoutingDisabled) as info:
        project_from_request(header=None, suffix="x", messages=[], settings=s)
    assert classify(info.value).http_status == 400
    assert classify(info.value).code == "project_routing_disabled"


def test_bare_at_and_long_names_are_400():
    s = Settings(project_header=True)
    with pytest.raises(ProjectError):
        project_from_request(header=None, suffix="", messages=[], settings=s)
    with pytest.raises(ProjectError):
        project_from_request(header="x" * 151, suffix=None, messages=[], settings=s)
    assert project_from_request(header="x" * 150, suffix=None, messages=[], settings=s).name == "x" * 150


def test_name_equal_to_default_resolves_to_default_with_pin():
    s = Settings(project="work", project_id="pid", project_header=True)
    assert project_from_request(header="work", suffix=None, messages=[], settings=s) == ProjectRef("work", "pid", "default", False)


@pytest.mark.parametrize("line, expected", [
    ("project directory: /home/me/alpha", "alpha"),
    ("Project Directory:\t/home/me/alpha/", "alpha"),
    ("project directory: C:\\code\\alpha.", "alpha"),
    ("project directory: `/home/me/my alpha`", "my alpha"),
    ('project directory: "/home/me/my alpha"', "my alpha"),
    ("project directory: '/x/alpha'),", "alpha"),
    ("(project directory: /x/alpha)", "alpha"),
    ("see project directory: /x/alpha and more text", "alpha"),
])
def test_prompt_directory_forms(line, expected):
    s = Settings(project_from_prompt=True)
    ref = project_from_request(header=None, suffix=None, messages=sys(f"You are helpful.\n{line}\n"), settings=s)
    assert ref is not None and ref.name == expected and ref.source == "prompt"


def test_prompt_in_developer_message_and_content_parts():
    s = Settings(project_from_prompt=True)
    msgs = [{"role": "developer", "content": [{"type": "text", "text": "project directory: /a/beta"}]}]
    assert project_from_request(header=None, suffix=None, messages=msgs, settings=s).name == "beta"


def test_prompt_not_read_when_disabled_or_from_user_messages():
    msgs = [{"role": "user", "content": "project directory: /a/beta"}]
    assert project_from_request(header=None, suffix=None, messages=msgs, settings=Settings(project_from_prompt=True)) is None
    assert project_from_request(header=None, suffix=None, messages=sys("project directory: /a/b"), settings=Settings()) is None


def test_prompt_map_and_allowed_list():
    s = Settings(project_from_prompt=True, project_map={"C:\\Code\\Alpha\\": "mapped"}, projects_allowed=("gamma",))
    mapped = project_from_request(header=None, suffix=None, messages=sys("project directory: c:/code/alpha"), settings=s)
    assert mapped == ProjectRef("mapped", None, "prompt", True)
    allowed = project_from_request(header=None, suffix=None, messages=sys("project directory: /x/Gamma"), settings=s)
    assert allowed == ProjectRef("Gamma", None, "prompt", True)
    other = project_from_request(header=None, suffix=None, messages=sys("project directory: /x/delta"), settings=s)
    assert other == ProjectRef("delta", None, "prompt", False)


def test_project_dir_key():
    assert project_dir_key("C:\\Code\\X\\") == project_dir_key("c:/code/x") == "c:/code/x"


# --- registry ----------------------------------------------------------------

async def test_finds_existing_project_by_exact_name(registry):
    qwen = Qwen([{"id": "a", "name": "Work"}, {"id": "b", "name": "work"}])
    assert await registry.ensure(name_ref("work"), qwen.transport, token="tok", account=None) == "b"
    assert qwen.count(*CREATE) == 0
    assert qwen.transport.called("fetch_json")[0]["token"] == "tok"


async def test_creates_missing_project_with_empty_instruction(registry):
    qwen = Qwen()
    pid = await registry.ensure(name_ref("new"), qwen.transport, token=None, account=None)
    assert pid == "p1"
    body = next(c["payload"] for c in qwen.transport.called("fetch_json") if c["method"] == "POST")
    assert body["name"] == "new"
    assert body["custom_instruction"] == "" and body["memory_span"] == "project_only" and body["files"] == []
    assert body["icon"]


async def test_create_without_id_relists(registry):
    qwen = Qwen(create_id=False)
    assert await registry.ensure(name_ref("new"), qwen.transport, token=None, account=None) == "p1"
    assert qwen.count(*LIST) == 2


async def test_limit_reached_refuses_create(registry):
    qwen = Qwen([{"id": f"x{i}", "name": f"n{i}"} for i in range(10)])
    with pytest.raises(ProjectLimitReached) as info:
        await registry.ensure(name_ref("eleventh"), qwen.transport, token=None, account=None)
    assert classify(info.value).code == "project_limit_reached"
    assert qwen.count(*CREATE) == 0


async def test_limit_comes_from_configs(registry):
    qwen = Qwen([{"id": "x", "name": "n"}], limit=1)
    with pytest.raises(ProjectLimitReached):
        await registry.ensure(name_ref("second"), qwen.transport, token=None, account=None)


async def test_cached_for_60s_then_rechecked(registry, clock):
    qwen = Qwen([{"id": "a", "name": "work"}])
    ref = name_ref("work")
    assert await registry.ensure(ref, qwen.transport, token=None, account=None) == "a"
    calls = len(qwen.transport.calls)
    clock.now += 59
    assert await registry.ensure(ref, qwen.transport, token=None, account=None) == "a"
    assert len(qwen.transport.calls) == calls
    clock.now += 2
    assert await registry.ensure(ref, qwen.transport, token=None, account=None) == "a"
    await asyncio.gather(*registry._rechecks.values())  # the re-check runs in the background
    assert qwen.count("GET", "/api/v2/projects/a") == 1
    assert qwen.count(*LIST) == 1


async def test_recheck_not_found_resolves_again(registry, clock):
    qwen = Qwen([{"id": "a", "name": "work"}])
    ref = name_ref("work")
    assert await registry.ensure(ref, qwen.transport, token=None, account=None) == "a"
    qwen.deleted.add("a")
    clock.now += 61
    # This request goes on with the cached id; the background re-check drops it for the next one.
    assert await registry.ensure(ref, qwen.transport, token=None, account=None) == "a"
    await asyncio.gather(*registry._rechecks.values())
    assert await registry.ensure(ref, qwen.transport, token=None, account=None) == "p2"
    assert qwen.count(*CREATE) == 1


async def test_recheck_other_failure_keeps_id(registry, clock):
    qwen = Qwen([{"id": "a", "name": "work"}])
    ref = name_ref("work")
    await registry.ensure(ref, qwen.transport, token=None, account=None)
    qwen.transport.json_routes[("GET", "/api/v2/projects/a")] = {"success": False, "data": {"code": "unauthorized"}}
    clock.now += 61
    assert await registry.ensure(ref, qwen.transport, token=None, account=None) == "a"


async def test_cache_is_per_account(registry):
    qwen = Qwen([{"id": "a", "name": "work"}])
    await registry.ensure(name_ref("work"), qwen.transport, token="t1", account="acc1")
    await registry.ensure(name_ref("work"), qwen.transport, token="t2", account="acc2")
    await registry.ensure(name_ref("work"), qwen.transport, token="t1b", account="acc1")
    assert qwen.count(*LIST) == 2


async def test_concurrent_first_requests_create_once(registry):
    qwen = Qwen()
    original = qwen.transport.fetch_json

    async def slow(*args, **kwargs):
        await asyncio.sleep(0.005)
        return await original(*args, **kwargs)

    qwen.transport.fetch_json = slow
    ids = await asyncio.gather(*(registry.ensure(name_ref("new"), qwen.transport, token=None, account=None) for _ in range(5)))
    assert set(ids) == {"p1"}
    assert qwen.count(*CREATE) == 1


async def test_negative_cache_for_non_creatable_names(registry, clock):
    qwen = Qwen()
    ref = name_ref("nope", creatable=False, source="header")
    with pytest.raises(ProjectNotFound) as info:
        await registry.ensure(ref, qwen.transport, token=None, account=None)
    assert classify(info.value).http_status == 400
    with pytest.raises(ProjectNotFound):
        await registry.ensure(ref, qwen.transport, token=None, account=None)
    assert qwen.count(*LIST) == 1
    clock.now += 61
    with pytest.raises(ProjectNotFound):
        await registry.ensure(ref, qwen.transport, token=None, account=None)
    assert qwen.count(*LIST) == 2
    # A creatable reference to the same name ignores the negative entry.
    assert await registry.ensure(name_ref("nope"), qwen.transport, token=None, account=None) == "p1"


async def test_pinned_id_is_checked_never_created(registry):
    qwen = Qwen([{"id": "a", "name": "work"}])
    pinned = ProjectRef("work", "a", "default", False)
    assert await registry.ensure(pinned, qwen.transport, token=None, account=None) == "a"
    qwen.transport.json_routes[("GET", "/api/v2/projects/gone")] = {"success": False, "data": {"code": "Not_Found"}}
    with pytest.raises(ProjectNotFound):
        await registry.ensure(ProjectRef(None, "gone", "default", False), qwen.transport, token=None, account=None)
    assert qwen.count(*CREATE) == 0


async def test_expired_login_is_auth_error(registry):
    transport = FakeTransport(json_routes={LIST: {"success": False, "data": {"code": "unauthorized"}}})
    with pytest.raises(AuthError):
        await registry.ensure(name_ref("x"), transport, token=None, account=None)


async def test_warns_once_for_instruction_or_files(registry, caplog, clock):
    qwen = Qwen([{"id": "a", "name": "work", "custom_instruction": "Be terse"}, {"id": "b", "name": "docs"}],
                files={"b": [{"id": "f"}]})
    with caplog.at_level(logging.WARNING, logger="qwen_proxy.projects"):
        await registry.ensure(name_ref("work"), qwen.transport, token=None, account=None)
        clock.now += 61
        await registry.ensure(name_ref("work"), qwen.transport, token=None, account="other")
    warnings = [r for r in caplog.records if "instruction" in r.getMessage()]
    assert len(warnings) == 1
    set_settings(Settings(project="work"))
    assert "instruction" in registry.health()["warning"]
    await registry.ensure(name_ref("docs"), qwen.transport, token=None, account=None)
    assert "1 file" in registry.health()["warning"]


async def test_clean_project_has_no_warning(registry):
    qwen = Qwen([{"id": "a", "name": "work", "custom_instruction": ""}])
    await registry.ensure(name_ref("work"), qwen.transport, token=None, account=None)
    assert registry.health()["warning"] is None


async def test_prompt_project_falls_back_to_default(registry, caplog):
    set_settings(Settings(project="dflt"))
    qwen = Qwen([{"id": "d", "name": "dflt"}])
    ref = ProjectRef("unknown", None, "prompt", False)
    with caplog.at_level(logging.INFO, logger="qwen_proxy.projects"):
        assert await registry.ensure(ref, qwen.transport, token=None, account=None) == "d"
    assert any(r.levelno == logging.INFO and "default" in r.getMessage() for r in caplog.records)
    assert registry.health()["last"] == {"name": "dflt", "id": "d", "source": "default"}


async def test_prompt_project_limit_falls_back_with_warning(registry, caplog):
    set_settings(Settings())
    qwen = Qwen([{"id": f"x{i}", "name": f"n{i}"} for i in range(10)])
    with caplog.at_level(logging.INFO, logger="qwen_proxy.projects"):
        assert await registry.ensure(ProjectRef("new", None, "prompt", True), qwen.transport, token=None, account=None) is None
    assert any(r.levelno == logging.WARNING and "default" in r.getMessage() for r in caplog.records)


async def test_prompt_long_name_never_400(registry):
    set_settings(Settings())
    assert await registry.ensure(ProjectRef("x" * 200, None, "prompt", True), Qwen().transport, token=None, account=None) is None


async def test_header_errors_stay_400(registry):
    set_settings(Settings(project="dflt"))
    qwen = Qwen([{"id": "d", "name": "dflt"}])
    with pytest.raises(ProjectNotFound):
        await registry.ensure(ProjectRef("unknown", None, "header", False), qwen.transport, token=None, account=None)


async def test_none_ref_is_no_project(registry):
    assert await registry.ensure(None, FakeTransport(), token=None, account=None) is None


def test_health_shape(registry):
    set_settings(Settings(project="p", project_id="pid"))
    assert registry.health() == {"name": "p", "id": "pid", "warning": None, "last": None}
