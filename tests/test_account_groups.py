"""Groups of accounts through the server: the first account of a project's group answers, on every endpoint, and never one
outside it. test_moving.py has the moves. The world is test_accounts_server's: create_app over the real client,
transport and Qwen Code route, fake Chromes and code_fakes' gateway."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from account_fakes import CODE_A, CODE_B, ID_A, ID_B, browser_account, configure, local
from qwen_proxy import accounts, cdp, cli
from qwen_proxy.account_runtime import RUNTIMES
from qwen_proxy.accounts import DEFAULT, Group
from qwen_proxy.server import eventlog, moving
from qwen_proxy.server.app import create_app
from qwen_proxy.settings import Settings, set_settings
from qwen_proxy.usage import USAGE
from test_accounts import refuse_opening
from test_accounts_server import CHAT, HI, Resp, ask, code, on, refused, sent, used, weekly, world  # noqa: F401 (fixtures)
from test_b_browser import quiet_captcha  # noqa: F401 (autouse fixture)
from test_integration_chat import fresh_state, jwt  # noqa: F401 (autouse fixture)

BOTH = pytest.mark.parametrize("stream", [False, True], ids=["whole", "stream"])
WORK = {"X-Qwen-Project": "work"}


def use(**changes) -> None:
    set_settings(Settings(**{"chat_title": "", "update_check": False, "project_header": True} | changes))


def group(world, *groups: Group, configs=None) -> None:  # noqa: F811
    configure(*(configs or accounts.load() or world.configs), groups=groups)


def command(*args: str) -> int:
    done = cli.main(["accounts", *args])
    use()                                                                 # the command line loads settings of its own
    return done


@pytest.fixture(autouse=True)
def projects_per_request(world):  # noqa: F811
    use()


# -- which project uses which group ------------------------------------------------------------------


@BOTH
@pytest.mark.parametrize("how", ["header", "any case", "suffix", "prompt", "default"])
async def test_a_project_runs_on_the_first_account_of_its_group_and_never_on_the_default(world, how, stream):  # noqa: F811
    group(world, Group("office", (ID_B, ID_A), projects=("WORK" if how == "any case" else "work",)))
    body, headers = {"stream": stream}, {}
    if how in ("header", "any case"):
        headers = WORK
    elif how == "suffix":
        body["model"] = "qwen4-max@work"
    elif how == "prompt":
        use(project_from_prompt=True)
        body["messages"] = [{"role": "system", "content": "Project directory: D:/code/work"}, *HI]
    else:
        use(project="work")
    reply = await ask(world.http, headers=headers, **body)
    assert reply.status_code == 200 and "same answer" in reply.text, reply.text
    assert sent(world) == (0, 0, 1) and world.default.calls == []
    assert [c["project_id"] for c in world.b.created] == ["project-b"]
    assert eventlog.REQUESTS.recent()[0].as_dict()["account"] == ID_B


@BOTH
async def test_a_project_in_no_group_runs_on_the_default_account_or_the_group_for_the_rest(world, stream):  # noqa: F811
    group(world, Group("office", (ID_A,), projects=("work",)))
    assert (await ask(world.http, stream=stream)).status_code == 200
    assert sent(world) == (1, 0, 0)
    group(world, Group("office", (ID_A,), projects=("work",)), Group("home", (ID_B,), other_projects=True))
    assert (await ask(world.http, stream=stream)).status_code == 200
    assert sent(world) == (1, 0, 1)
    assert (await ask(world.http, headers=WORK, stream=stream)).status_code == 200
    assert sent(world) == (1, 1, 1)


async def test_every_endpoint_with_a_project_keeps_to_the_group(world):  # noqa: F811
    group(world, Group("office", (ID_A,), projects=("work",)))
    for path, body in (("/v1/completions", {"prompt": "hi"}), ("/v1/images/generations", {"prompt": "hi"}),
                       ("/v1/videos/generations", {"prompt": "hi"}), ("/v1/audio/speech", {"input": "hi"})):
        before = len(world.a.created)
        await world.http.post(path, json=body, headers=WORK)
        assert len(world.a.created) > before, path
        assert world.default.calls == [] and world.b.created == [], path
    use(project="work")
    for path in ("/v1/models", "/v1/usage"):                             # no project: the default account's, as ever
        assert (await world.http.get(path)).status_code == 200
    assert world.default.calls != []


async def test_a_limit_of_the_first_account_moves_nothing_unless_rotation_is_on(world):  # noqa: F811
    group(world, Group("office", (ID_A, ID_B), projects=("work",)))
    world.a.routes["/api/v2/chats/new"] = Resp(status=429, text=json.dumps(
        {"success": False, "data": {"code": "quota_exhausted", "details": "You have reached the limit."}}))
    for _ in range(2):
        refused(await ask(world.http, headers=WORK), 429, "quota_exhausted")
    assert sent(world) == (0, 0, 0) and world.b.created == [] and world.default.calls == []


@BOTH
async def test_a_move_over_the_real_transport_starts_a_chrome_the_proxy_never_used_once(world, monkeypatch, stream):  # noqa: F811
    use(rotate=True)
    group(world, Group("office", (ID_A, ID_B), projects=("work",)))
    for chrome in (world.a, world.b):
        chrome.routes[f"/api/v2/projects/project-{chrome.name}"] = Resp(text=json.dumps(
            {"success": True, "data": {"id": f"project-{chrome.name}", "name": "work", "custom_instruction": ""}}))
    world.a.routes["/api/v2/chats/new"] = Resp(status=429, text=json.dumps(
        {"success": False, "data": {"code": "quota_exhausted", "details": "You have reached the limit."}}))
    real, up, launched = cdp.probe, False, []

    async def probe(port, *args):
        return await real(port, *args) if up or port != world.b.port else None

    async def launch(*, port, **kwargs):
        nonlocal up
        launched.append(port)
        up = True
        return "process"

    monkeypatch.setattr(cdp, "probe", probe)
    monkeypatch.setattr(cdp, "launch_chrome", launch)
    monkeypatch.setattr(cdp, "_terminate", lambda proc: None)
    reply = await ask(world.http, headers=WORK, stream=stream)
    assert reply.status_code == 200 and "same answer" in reply.text, reply.text
    assert launched == [world.b.port] and sent(world) == (0, 0, 1) and [c["project_id"] for c in world.b.created] == ["project-b"]
    assert eventlog.REQUESTS.recent()[0].as_dict()["account"] == ID_B
    for _ in range(200):
        if world.b.requests("/api/v2/models/"):
            break
        await asyncio.sleep(0.01)
    assert world.b.requests("/api/v2/models/")                               # its model list is read, as at any first use


@BOTH
async def test_after_a_restart_a_move_starts_the_second_accounts_chrome_again(world, monkeypatch, stream):  # noqa: F811
    """The first proxy's end closed the Chrome it had started, and the new one knows neither limits nor homes."""
    use(rotate=True)
    group(world, Group("office", (ID_A, ID_B), other_projects=True))
    world.a.routes["/api/v2/chats/new"] = Resp(status=429, text=json.dumps(
        {"success": False, "data": {"code": "quota_exhausted", "details": "You have reached the limit."}}))
    real, up, launched = cdp.probe, False, []

    async def probe(port, *args):
        return await real(port, *args) if up or port != world.b.port else None

    async def launch(*, port, **kwargs):
        nonlocal up
        launched.append(port)
        up = True
        return "process"

    def terminate(proc):
        nonlocal up
        up = False

    monkeypatch.setattr(cdp, "probe", probe)
    monkeypatch.setattr(cdp, "launch_chrome", launch)
    monkeypatch.setattr(cdp, "_terminate", terminate)
    said = [{"role": "user", "content": "first"}, {"role": "assistant", "content": "same answer"},
            {"role": "user", "content": "second"}]
    backend = SimpleNamespace(transport=world.default, close=lambda: asyncio.sleep(0))
    for turn, messages in enumerate((said[:1], said), 1):
        moving.clear()
        app = create_app(backend_factory=lambda: backend)
        async with app.router.lifespan_context(app), local(app) as http:
            assert not RUNTIMES._web and not up
            reply = await ask(http, messages=messages, stream=stream)
            assert reply.status_code == 200 and "same answer" in reply.text, reply.text
            assert launched == [world.b.port] * turn and sent(world) == (0, 0, turn)
        assert not up                                                         # the proxy's own Chrome ends with it
    prompt = json.dumps(world.b.sent[1])
    assert "first" in prompt and "second" in prompt                           # a new chat with the whole history


# -- a first account that cannot be used ---------------------------------------------------------------


@BOTH
async def test_a_disabled_or_removed_first_account_gives_the_next_one_and_never_one_outside(world, stream, capsys):  # noqa: F811
    office = Group("office", (ID_A, ID_B), projects=("work",))
    group(world, office, configs=(browser_account(ID_A, "work", world.a.port, enabled=False), world.configs[1]))
    assert (await ask(world.http, headers=WORK, stream=stream)).status_code == 200
    assert sent(world) == (0, 0, 1)
    assert command("remove", "work") == 0
    assert (await ask(world.http, headers=WORK, stream=stream)).status_code == 200
    assert sent(world) == (0, 0, 2)
    assert command("disable", "home") == 0
    assert "every browser account of group office is disabled" in refused(
        await ask(world.http, headers=WORK, stream=stream), 403, "account_disabled")
    assert command("remove", "home") == 0
    assert "no browser account" in refused(await ask(world.http, headers=WORK, stream=stream), 400, "account_error")
    assert sent(world) == (0, 0, 2) and world.default.calls == []


@BOTH
async def test_a_first_account_that_is_not_signed_in_is_an_error_and_not_the_next_one(world, stream):  # noqa: F811
    group(world, Group("office", (ID_A, ID_B), projects=("work",)))
    world.a.tab().token = None
    refused(await ask(world.http, headers=WORK, stream=stream), 401, "account_not_signed_in")
    assert sent(world) == (0, 0, 0) and world.default.calls == []


def renamed(old: str, new: str):
    return lambda text: text.replace(old, new)


@BOTH
@pytest.mark.parametrize("edit", [
    renamed('"groups"', '"Groups"'), renamed('"groups"', '"group"'), renamed('"groups"', '"groups'), lambda text: "",
    lambda text: f"[{text}]", renamed('"version": 1', '"version": 2'), renamed('"name"', '"Name"'), lambda text: "\udcff"],
    ids=["Groups", "group", "no quote", "emptied", "list", "version", "in a group", "not text"])
async def test_a_hand_edit_that_breaks_the_groups_stops_requests_and_never_means_the_default(world, edit, stream):  # noqa: F811
    group(world, Group("office", (ID_A,), projects=("work",)))
    assert (await ask(world.http, headers=WORK, stream=stream)).status_code == 200
    path = accounts.accounts_path()
    path.write_bytes(edit(path.read_text(encoding="utf-8")).encode("utf-8", "surrogateescape"))
    for headers in (WORK, {}):
        said = refused(await ask(world.http, headers=headers, stream=stream), 503, "accounts_unreadable")
        assert "groups cannot be used" in said and "accounts.json: " in said
    assert world.default.calls == [] and sent(world) == (0, 1, 0)
    assert (await world.http.get("/v1/models")).status_code == 200
    assert (await ask(world.http, headers={"Authorization": f"Bearer {jwt()}"})).status_code == 200  # in no group


@BOTH
@pytest.mark.parametrize(("times", "status"), [(3, 200), (99, 503)])
@pytest.mark.parametrize("account", [None, "work"])
async def test_a_request_while_the_file_is_replaced_waits_a_moment(world, monkeypatch, times, status, account, stream):  # noqa: F811
    group(world, Group("office", (ID_A,), projects=("work",)))
    slept = refuse_opening(monkeypatch, times)
    reply = await ask(world.http, account, headers=WORK, stream=stream)
    assert reply.status_code == status, reply.text
    assert sent(world) == (0, int(status == 200), 0) and world.default.calls == [] and slept == []


async def test_the_wait_for_the_file_tells_a_caller_from_elsewhere_nothing(world, monkeypatch):  # noqa: F811
    group(world, Group("office", (ID_A,), projects=("work",)))
    refuse_opening(monkeypatch, 99)
    async with local(world.app, client=("192.168.1.3", 5)) as http:
        assert "accounts.json" not in refused(await ask(http, headers=WORK), 503, "accounts_unreadable")


# -- what is pinned ------------------------------------------------------------------------------------


async def test_a_named_account_and_a_chats_own_account_win_over_the_group(world, caplog):  # noqa: F811
    old = (await ask(world.http)).json()["conversation_id"]
    group(world, Group("office", (ID_A,), projects=("work",)), Group("home", (ID_B,), other_projects=True))
    assert (await ask(world.http, "default")).status_code == 200
    assert (await ask(world.http, "home", headers=WORK)).status_code == 200
    assert (await ask(world.http, conversation_id=old)).status_code == 200
    assert sent(world) == (3, 0, 1)
    mine = (await ask(world.http, headers=WORK)).json()["conversation_id"]
    assert (await ask(world.http, conversation_id=mine)).status_code == 200  # the rest is "home"'s, this chat is not
    assert sent(world) == (3, 2, 1)


async def test_a_callers_own_api_key_is_in_no_group(world):  # noqa: F811
    group(world, Group("office", (ID_A,), projects=("work",), other_projects=True))
    key = {"Authorization": f"Bearer {jwt()}"}
    for body in ({}, {"token": jwt()}):
        assert (await ask(world.http, headers=None if body else key, **body)).status_code == 200
    assert sent(world) == (2, 0, 0)
    refused(await ask(world.http, headers=key | {"X-Qwen-Group": "office"}), 409, "account_conflict")


async def test_chats_a_project_has_elsewhere_stay_there_and_the_log_says_so_once(world, caplog):  # noqa: F811
    default_key = jwt(tag="configured")
    from qwen_proxy.apikey import account_id
    from qwen_proxy.chat_log import CHATS, ChatRecord

    use(api_key=default_key)
    for n, owner in enumerate((None, account_id(default_key), ID_B, ID_A, "f" * 64)):
        CHATS.add(ChatRecord(f"0000000{n}-0000-4000-8000-000000000000", owner, None, "Work", "t", "qwen4-max", 1.0, 1.0))
    group(world, Group("office", (ID_A,), projects=("work",)))
    for _ in range(2):
        assert (await ask(world.http, headers=WORK)).status_code == 200
    said = [r.message for r in caplog.records if "They stay there" in r.message]
    assert len(said) == 1 and "3 recorded chat(s)" in said[0] and "group office" in said[0]
    assert sent(world) == (0, 2, 0) and {r.account for r in CHATS.records()} >= {None, ID_B}


async def test_a_prompt_project_does_not_fall_back_to_a_project_of_another_group(world):  # noqa: F811
    use(project="work", project_from_prompt=True)
    messages = [{"role": "system", "content": "Project directory: D:/code/nosuch"}, *HI]
    group(world, Group("office", (ID_B,), projects=("work",)), Group("rest", (ID_A,), other_projects=True))
    assert (await ask(world.http, messages=messages)).status_code == 200
    assert [c.get("project_id") for c in world.a.created] == [None] or [c["project_id"] for c in world.a.created] == [""]
    group(world, Group("rest", (ID_A,), other_projects=True))             # not in another group: as without groups
    assert (await ask(world.http, messages=[*messages[:1], {"role": "user", "content": "new"}])).status_code == 200
    assert world.a.created[-1]["project_id"] == "project-a" and world.b.created == []


# -- X-Qwen-Group -----------------------------------------------------------------------------------------


async def test_the_header_names_a_group(world):  # noqa: F811
    group(world, Group("office", (ID_A,), projects=("work",)), Group("private", (ID_B,)))
    assert (await ask(world.http, headers={"X-Qwen-Group": "Private"})).status_code == 200
    assert sent(world) == (0, 0, 1)
    refused(await ask(world.http, headers={"X-Qwen-Group": "nobody"}), 400, "unknown_group")
    refused(await ask(world.http, headers=WORK | {"X-Qwen-Group": "private"}), 409, "account_conflict")
    refused(await ask(world.http, "work", headers={"X-Qwen-Group": "private"}), 409, "account_conflict")
    assert (await ask(world.http, "home", headers={"X-Qwen-Group": "private"})).status_code == 200
    twice = await world.http.post(CHAT, json={"messages": HI}, headers=[("X-Qwen-Group", "office"), ("X-Qwen-Group", "private")])
    refused(twice, 400, "invalid_request")
    assert sent(world) == (0, 0, 2) and world.default.calls == []
    theirs = (await ask(world.http)).json()["conversation_id"]
    refused(await ask(world.http, headers={"X-Qwen-Group": "private"}, conversation_id=theirs), 409, "account_conflict")


async def test_a_reset_card_is_never_spent_on_a_group(world):  # noqa: F811
    use(allow_api_reset=True)
    group(world, Group("office", (ID_A,)))
    reply = await world.http.post("/v1/usage/reset", json={"grant_id": "g", "confirm": True}, headers={"X-Qwen-Group": "office"})
    assert "one login" in refused(reply, 400, "invalid_request") and world.default.calls == []


# -- who may -----------------------------------------------------------------------------------------------


async def test_a_caller_from_elsewhere_reaches_no_added_account_through_a_project(world):  # noqa: F811
    group(world, Group("office", (ID_A,), projects=("work",)), Group("mixed", (ID_B, DEFAULT), other_projects=True))
    async with local(world.app, client=("192.168.1.3", 5)) as http:
        refused(await ask(http, headers=WORK), 403, "account_forbidden")
        assert sent(world) == (0, 0, 0)
        assert (await ask(http)).status_code == 200                       # the default account is in the group
    assert sent(world) == (1, 0, 0)
    assert (await ask(world.http)).status_code == 200
    assert sent(world) == (1, 0, 1)


async def test_a_caller_from_elsewhere_learns_nothing_about_groups(world, code):  # noqa: F811
    use(code_mode="explicit")
    group(world, Group("office", (ID_A,), projects=("work",)), Group("mixed", (DEFAULT, ID_B), (CODE_B,), other_projects=True))
    key = {"Authorization": f"Bearer {jwt()}"}
    async with local(world.app, client=("192.168.1.3", 5)) as http:
        replies = [await ask(http, headers=headers) for headers in (
            {"X-Qwen-Group": "nobody"}, {"X-Qwen-Group": "office"}, {"X-Qwen-Group": "mixed"}, {"X-Qwen-Group": ""},
            {"X-Qwen-Group": "office"} | WORK, {"X-Qwen-Group": "nobody"} | WORK, {"X-Qwen-Group": "office"} | key, WORK)]
        replies += [await http.get("/v1/models", headers={"X-Qwen-Group": name}) for name in ("nobody", "office")]
        replies += [await http.post(CHAT, json={"messages": HI}, headers=[("X-Qwen-Group", "a"), ("X-Qwen-Group", "b")])]
        replies += [await ask(http, model="code/qwen4-max")]              # the group has no default Qwen Code login
        configure()
        replies += [await ask(http, headers={"X-Qwen-Group": "office"})]  # and without any group
        assert len({(r.status_code, r.text) for r in replies}) == 1
        assert "group that only a client" in refused(replies[0], 403, "account_forbidden")
        accounts.accounts_path().write_text('{"version": 1, "groups": [{"name": "secretname", "x": 1}]}', encoding="utf-8")
        said = refused(await ask(http, headers=WORK), 503, "accounts_unreadable")
        assert "secretname" not in said and "accounts.json" not in said
    assert sent(world) == (0, 0, 0) and used(code) == []


# -- Qwen Code ---------------------------------------------------------------------------------------------


async def test_qwen_code_turns_stay_in_the_group_too(world, code):  # noqa: F811
    use(code_mode="explicit")
    group(world, Group("office", (ID_B,), (CODE_B,), ("work",)), Group("rest", (ID_A,), (), other_projects=True))
    reply = await ask(world.http, headers=WORK, model="code/qwen4-max")
    assert reply.status_code == 200, reply.text
    assert used(code) == [CODE_B]
    assert "group rest has no Qwen Code account" in refused(await ask(world.http, model="code/qwen4-max"), 400, "invalid_request")
    known = accounts.load()
    configure(*(c if c.id != CODE_B else type(c)(c.id, c.label, c.credentials, enabled=False) for c in known), groups=known.groups)
    refused(await ask(world.http, headers=WORK, model="code/qwen4-max"), 403, "account_disabled")
    assert used(code) == [CODE_B] and world.default.calls == [] and sent(world) == (0, 0, 0)


async def test_a_code_account_never_gets_the_project_of_another_login_of_the_group(world, code):  # noqa: F811
    """Its weekly limit is its own browser account's, and so are the instructions it may be sent."""
    use(code_mode="prefer")
    for chrome, name in ((world.a, "a"), (world.b, "b")):
        chrome.routes[f"/api/v2/projects/project-{name}"] = Resp(text=json.dumps({"success": True, "data": {
            "id": f"project-{name}", "name": "work", "custom_instruction": f"INSTRUCTION {name}"}}))
    group(world, Group("office", (ID_B, ID_A), (CODE_A,), ("work",)))
    weekly(RUNTIMES.choose("work").web.usage, 80.0)                       # the login of CODE_A
    weekly(RUNTIMES.choose("home").web.usage, 1.0)
    weekly(USAGE, 1.0)
    for _ in range(2):
        reply = await ask(world.http, headers=WORK)
        assert reply.status_code == 200 and reply.headers.get("X-Qwen-Backend") == "code", reply.text
    assert used(code) == [CODE_A, CODE_A] and "INSTRUCTION b" not in json.dumps(code.fake.chat_bodies)
