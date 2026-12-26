"""The dashboard's routes about the accounts, their sign-ins and groups, and the estimated use of the web chat models.

Public API: add_routes.

Reading starts no Chrome and asks Qwen nothing: what the running accounts know, accounts.json, the login files and sends.db.
A sign-in is waited for by ``signin``, never by a request; ``removing`` takes an account out. Changes go through ``account_changes``, as the command line's do, in a thread: they wait for a lock. A caller that may not use
the added accounts (``app._trusted_caller``) sees the default one only and one sentence, the same whether there are others. No
email, token, title or path is in an answer.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Request

from .. import account_changes, accounts, rotation
from ..account_runtime import DEFAULT_CODE, DEFAULT_WEB, RUNTIMES
from ..accounts import BROWSER, CODE, DEFAULT, Accounts, Group
from ..contracts import ChatBackend
from ..errors import AccountConflict, AccountForbidden, ConfigError, InvalidRequest, QwenError
from ..signin import SIGNINS
from . import eventlog, removing

__all__ = ["add_routes"]

log = logging.getLogger("qwen_proxy.server")

MAX_MOVES = 20
_NOT_SHOWN = "added accounts and groups are only shown to, and changed from, this computer or a trusted WireGuard peer"
_PATH = re.compile(r"""[A-Za-z]:[\\/]|\\\\|(?:^|[\s'"(])~?/\w""")
_GROUP_FIELDS = (BROWSER, CODE, "projects", "other_projects")


def _utc(epoch: float | None) -> str | None:
    return None if epoch is None else datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch(iso: Any) -> float | None:
    """Of a time as the other records keep it: ISO with an offset; Qwen's own words are none."""
    try:
        moment = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return None
    return moment.timestamp() if moment.tzinfo is not None else None


def _plain(exc: ConfigError, asked: Iterable[str] = ()) -> str:
    """A problem with accounts.json for an answer and the log, without a path or an address the file holds. ``asked``: the
    request's own words, which may be named to whoever sent them."""
    text = str(exc).replace(str(accounts.accounts_path()), "accounts.json")
    rest = text
    for word in asked:
        rest = rest.replace(repr(word), "").replace(repr(word[:40]), "")
    return "accounts.json has a problem; `qwen-proxy accounts list` says which" if "@" in rest or _PATH.search(rest) else text


# ---------------------------------------------------------------------------
# GET /ui/api/accounts


def _read() -> tuple[Accounts, str | None, dict[str, tuple[bool, bool]], set[str]]:
    """accounts.json, what is wrong with it, for each Qwen Code account whether it is logged in and verified, and the accounts
    whose profile or login the proxy may delete."""
    from ..code.auth import CodeAuth

    try:
        known = accounts.load()
    except ConfigError as exc:
        return Accounts(), _plain(exc), {}, set()
    logins = {c.id: (CodeAuth(path=c.path).load() is not None, accounts.verified(c.id)) for c in known.code}
    return known, None, logins, {a.id for a in known if account_changes.keep_reason(a) is None}


def _row(kind: str, model: str | None = None, since: float | None = None, until: float | None = None) -> dict[str, Any]:
    return {"kind": kind, "model": model, "since": _utc(since), "until": _utc(until)}


def _web_limits(web: Any) -> list[dict[str, Any]]:
    found = [_row(*limit) for limit in web.usage.limits()]
    shown = web.captcha.snapshot()
    if shown["pending"]:
        found.append(_row("captcha", since=shown["since"]))
    if shown.get("blocked"):
        found.append(_row("block", since=shown["blocked"]["since"], until=shown["blocked"]["until"]))
    return found


def _code_limits(route: Any, left: float | None) -> list[dict[str, Any]]:
    from ..code.router import current_reserve

    found, state = [], route.state
    if state.exhausted():
        found.append(_row("code_quota", until=state.exhausted_until))
    elif left is not None and left <= current_reserve():
        found.append(_row("reserve", until=_epoch((route.web.usage.parts.get("agent") or {}).get("resets_at"))))
    if state.cooling():
        found.append(_row("code_rate", until=state.cooldown_until))
    return found


def _running(web: Any, transport: Any) -> bool | None:
    """Whether the account's Chrome runs, as far as it is known without asking it."""
    from .moving import not_running

    page, process = getattr(transport, "_page", None), getattr(transport, "_proc", None)
    if page is not None and not page.closed or process is not None and process.poll() is None:
        return True
    return False if not_running(web.id or DEFAULT) else None


def _browser(web: Any, transport: Any) -> dict[str, Any]:
    return {"running": _running(web, transport), "signed_in": web.switches.logged_in, "login_problem": web.switches.login_problem,
            "limits": _web_limits(web)}


def _code(route: Any) -> dict[str, Any]:
    from ..code.router import fresh_pct

    left = fresh_pct(route.web.usage)
    return {"weekly_left_pct": left, "limits": _code_limits(route, left)}


def _signin(account_id: str) -> dict[str, Any] | None:
    found = SIGNINS.get(account_id)
    return None if found is None else {
        "state": found.state, "reason": found.reason, "message": found.message, "since": _utc(found.since), "until": _utc(found.until),
        "url": found.url, "code": found.code}


def _accounts_body(known: Accounts, error: str | None, logins: Mapping[str, tuple[bool, bool]], deletable: Collection[str],
                   default: ChatBackend | None, *, trusted: bool = True) -> dict[str, Any]:
    from ..chat_log import CHATS
    from ..settings import get_settings

    rules = rotation.current_rules(get_settings())
    groups = {(kind, i): g.name for g in known.groups for kind in (BROWSER, CODE) for i in getattr(g, kind)}
    chats = Counter(record.account for record in CHATS.current()) if known.browser else {}  # as last read

    def row(kind: str, account: Any, **more: Any) -> dict[str, Any]:
        whose = {"id": DEFAULT, "label": DEFAULT, "default": True, "enabled": True} if account is None else {
            "id": account.id, "label": account.label, "default": False, "enabled": account.enabled}
        if account is not None:
            more |= {"signin": _signin(account.id), "deletable": account.id in deletable}
        return {**whose, "group": groups.get((kind, whose["id"])), **more}

    browser = [row(BROWSER, None, **_browser(DEFAULT_WEB, getattr(default, "transport", None)),
                   signin=_signin(DEFAULT) if trusted else None)]
    for account in known.browser:
        web = RUNTIMES._web.get(account.id)  # one that no request used yet is not made for this
        browser.append(row(BROWSER, account, chats=chats.get(account.id, 0), **({"running": None, "signed_in": None, "login_problem": None, "limits": []}
                                                if web is None else _browser(web, web.client().transport if web.started else None))))
    code = [row(CODE, None, logged_in=DEFAULT_CODE.route.auth.load() is not None, verified=None, linked_browser=DEFAULT,
                signin=None, **_code(DEFAULT_CODE.route))]
    for account in known.code:
        runtime, (logged_in, verified) = RUNTIMES.running_code(account), logins[account.id]
        if runtime is not None:
            logged_in = runtime.route.auth.load() is not None  # it can hold a login the disk did not take
            verified = verified if runtime._confirmed is None else runtime._confirmed
        code.append(row(CODE, account, logged_in=logged_in, verified=verified, linked_browser=account.browser,
                        **({"weekly_left_pct": None, "limits": []} if runtime is None else _code(runtime.route))))
    return {
        "configured": error is not None or bool(known) or bool(known.groups), "error": error,
        "rotation": {"on": rules.on, "captcha": rules.captcha, "order": rules.order, "return": rules.go_back,
                     "events": [event for event in rotation.EVENTS if event in rules.events]},
        "browser": browser, "code": code,
        "groups": [{"name": g.name, "browser": list(g.browser), "code": list(g.code), "projects": list(g.projects),
                    "other_projects": g.other_projects} for g in known.groups],
        "moves": _moves(),
    }


def _moves() -> list[dict[str, Any]]:
    """The latest moves of the requests that are over."""
    from ..usage import model_key

    found = []
    for summary in eventlog.REQUESTS.recent():
        began = _epoch(summary.t)
        for move in summary.moves:
            said = [*(["a backup model answers"] if move.get("backup") else []), *filter(None, [move.get("project")])]
            at = None if began is None else began + timedelta(milliseconds=move.get("ms") or 0).total_seconds()
            found.append((at or 0.0, {
                "time": _utc(at), "request_id": summary.id, "model": model_key(summary.model) or None,
                "route": move.get("route") or "web",
                "from": move["from"], "to": move["to"], "reason": move["event"], "note": "; ".join(said) or None}))
    return [move for _, move in sorted(found, key=lambda item: item[0], reverse=True)][:MAX_MOVES]


def _estimates() -> dict[str, Any]:
    from ..send_log import SENDS

    found = SENDS.estimates()
    try:
        ids = {DEFAULT, *(account.id for account in accounts.load())}
    except ConfigError:
        return found
    return {**found, "rows": [row for row in found["rows"] if row["account"] in ids]}  # the others were removed


# ---------------------------------------------------------------------------
# What a change asks for


def _group_of(name: str, body: Mapping[str, Any]) -> Group:
    from .dashboard import FieldErrors

    problems = {key: "not a field of a group" for key in body if key not in _GROUP_FIELDS}
    for field in _GROUP_FIELDS:
        # All of them: a list left out would empty it.
        if field not in body:
            problems[field] = f"{field} is missing"
        elif field == "other_projects":
            if not isinstance(body[field], bool):
                problems[field] = f"{field} must be true or false"
        elif not isinstance(body[field], list) or not all(isinstance(item, str) for item in body[field]):
            problems[field] = f"{field} must be a list of text"
    if problems:
        raise FieldErrors(problems)
    lists = {field: tuple(dict.fromkeys(item.strip() for item in body[field])) for field in (BROWSER, CODE, "projects")}
    return Group(name.strip(), **lists, other_projects=body["other_projects"])


def _account_fields(body: Mapping[str, Any]) -> dict[str, Any]:
    from .dashboard import FieldErrors

    kinds = {"label": (str, "text"), "enabled": (bool, "true or false"), "take_over": (bool, "true or false")}
    problems = {key: "only label and enabled (and take_over) can be changed here" for key in body if key not in kinds}
    problems |= {key: f"{key} must be {words}" for key, (kind, words) in kinds.items()
                 if key in body and not isinstance(body[key], kind)}
    if problems:
        raise FieldErrors(problems)
    if not body:
        raise InvalidRequest("nothing to change: send label, enabled or take_over")
    return {key: value.strip() if isinstance(value, str) else value for key, value in body.items()}


def _new_account(body: Mapping[str, Any]) -> dict[str, Any]:
    from .dashboard import FieldErrors

    kind = body.get("kind")
    if kind not in (BROWSER, CODE):
        raise FieldErrors({"kind": f"kind must be {BROWSER} or {CODE}"})
    fields = ("kind", "label", "take_over", *((BROWSER,) if kind == CODE else ()))
    problems = {key: f"not a field of a new {kind} account" for key in body if key not in fields}
    if not isinstance(body.get("label"), str) or not body["label"].strip():
        problems["label"] = "give the account a name"
    if not isinstance(body.get(BROWSER), (str, type(None))):
        problems.setdefault(BROWSER, "browser must be the id of a browser account, or null")
    if not isinstance(body.get("take_over", False), bool):
        problems["take_over"] = "take_over must be true or false"
    if problems:
        raise FieldErrors(problems)
    return {"label": body["label"].strip(), "take_over": body.get("take_over", False), **({"link": body.get(BROWSER)} if kind == CODE else {})}


def _what_goes(body: Mapping[str, Any], kind: str) -> dict[str, bool]:
    from .dashboard import FieldErrors

    delete = "delete_profile" if kind == BROWSER else "delete_credentials"
    fields = (delete, "forget_chats") if kind == BROWSER else (delete,)
    problems = {key: f"a {kind} account has no {key}" for key in body if key not in fields}
    problems |= {key: f"{key} must be true or false" for key in fields if not isinstance(body.get(key, False), bool)}
    if problems:
        raise FieldErrors(problems)
    return {"delete": body.get(delete, False), "forget_chats": body.get("forget_chats", False)}


# ---------------------------------------------------------------------------
# The routes


def add_routes(router: APIRouter, writes: list[Any], get_backend: Callable[[], Awaitable[ChatBackend]],
               current_backend: Callable[[], ChatBackend | None], signed_in: Callable[[Any, ChatBackend], None]) -> None:
    def only_trusted(request: Request) -> None:
        from .app import _trusted_caller

        if not _trusted_caller(request):
            raise AccountForbidden(_NOT_SHOWN)

    async def body() -> dict[str, Any]:
        from ..chat_log import CHATS

        state = await asyncio.to_thread(_read)
        if state[0].browser:
            with contextlib.suppress(OSError):  # counts only; a change of accounts may already be saved
                await CHATS.ready()
        return _accounts_body(*state, current_backend())

    @contextlib.contextmanager
    def refusals(asked: Iterable[str]) -> Iterator[None]:
        try:
            yield
        except ConfigError as exc:  # not Refused: no such account or group any more, a lock, a file that cannot be used
            refusal = (InvalidRequest if isinstance(exc, account_changes.Refused) else AccountConflict)(_plain(exc, asked))
            refusal.logged = _plain(exc)  # whoever typed an address may read it again, the log may not
            raise refusal from None
        except OSError as exc:
            raise QwenError(f"accounts.json cannot be written ({type(exc).__name__}); nothing was changed") from None

    async def told(before: Accounts, after: Accounts, more: Iterable[str] = ()) -> dict[str, Any]:
        result = await body()
        said = [*more, *account_changes.notes(before, after, [g for g in after.groups if g not in before.groups])]
        notice = " ".join(f"{text[:1].upper()}{text[1:]}." for text in said)
        return {**result, **({"notice": notice} if notice else {})}

    async def changed(edit: Callable[[Accounts], Accounts], what: str, asked: Iterable[str],
                      more: Callable[[], list[str]] = list) -> dict[str, Any]:
        with refusals(asked):
            before, after = await asyncio.to_thread(account_changes.change, edit)
        log.info("dashboard: %s", what)
        return await told(before, after, more())

    async def named(account_id: str) -> tuple[Accounts, Any]:
        """The accounts, and the added one with this id."""
        with refusals((account_id,)):
            known = await asyncio.to_thread(accounts.load)
            account = next((a for a in known if a.id == account_id), None)
            if account is None:
                raise account_changes.Missing(f"no account {account_id!r} (qwen-proxy accounts list)")
        return known, account

    async def sign_in(known: Accounts, account: Any) -> None:
        """Start waiting for a sign-in there; ``account`` None: the default one."""
        if account is not None and account.kind == CODE:
            SIGNINS.code(RUNTIMES._code_of(account, known))
            return
        web = DEFAULT_WEB if account is None else RUNTIMES.web(account)
        if account is not None and web.leaving:
            raise AccountConflict(f"{web.label} is being removed")
        if account is None:
            backend = await get_backend()
        else:
            web.unread = web.unread or not web.started  # read once somebody signed in
            backend = web.client()
        if getattr(backend.transport, "open_window", None) is None:
            raise AccountConflict("the default account uses an API key and no Chrome (QWEN_BROWSER=0), so there is no sign-in")
        SIGNINS.browser(web, backend.transport, default=current_backend, ready=lambda: signed_in(web, backend))

    @router.get("/ui/api/accounts")
    async def accounts_list(request: Request) -> dict[str, Any]:
        from .app import _trusted_caller

        if _trusted_caller(request, reads=True):
            return await body()
        return {**_accounts_body(Accounts(), None, {}, (), current_backend(), trusted=False), "error": _NOT_SHOWN, "moves": []}

    @router.post("/ui/api/accounts", dependencies=writes)
    async def account_add(request: Request) -> dict[str, Any]:
        from .app import _json_body
        from .dashboard import FieldErrors

        only_trusted(request)
        asked = await _json_body(request)
        fields = _new_account(asked)
        add = account_changes.add_browser if asked["kind"] == BROWSER else account_changes.add_code
        with refusals(()):
            try:
                before, after, account = await asyncio.to_thread(lambda: add(**fields))
            except account_changes.Missing:
                raise FieldErrors({BROWSER: "there is no such browser account any more"}) from None
            except account_changes.Refused as exc:  # what is new in the file is the name
                said = _plain(exc, (fields["label"],)).removeprefix(f"{asked['kind']} account {fields['label'][:40]!r}: ")
                raise FieldErrors({"label": said.replace("a label has", "a name has").replace("has this label", "has this name")}) from None
        log.info("dashboard: %s account %s added", account.kind, account.id)
        await sign_in(after, account)
        return {**await told(before, after), "added": account.id}

    @router.post("/ui/api/accounts/{account_id}/login", dependencies=writes)
    async def account_login(account_id: str, request: Request) -> dict[str, Any]:
        only_trusted(request)
        await sign_in(*(Accounts(), None) if account_id == DEFAULT else await named(account_id))
        return await body()

    @router.post("/ui/api/accounts/{account_id}/login/cancel", dependencies=writes)
    async def account_login_cancel(account_id: str, request: Request) -> dict[str, Any]:
        only_trusted(request)
        if account_id != DEFAULT:
            await named(account_id)
        await SIGNINS.cancel(account_id)
        return await body()

    @router.delete("/ui/api/accounts/{account_id}", dependencies=writes)
    async def account_delete(account_id: str, request: Request) -> dict[str, Any]:
        from .app import _json_body

        only_trusted(request)
        asked = await _json_body(request) if await request.body() else {}
        if account_id == DEFAULT:
            raise InvalidRequest("the default account cannot be removed")
        _, account = await named(account_id)
        what = _what_goes(asked, account.kind)
        with refusals((account_id,)):
            before, after, said = await removing.remove(account_id, **what)
        log.info("dashboard: %s account %s removed", account.kind, account_id)
        return await told(before, after, said)

    @router.put("/ui/api/accounts/groups/{name}", dependencies=writes)
    async def group_put(name: str, request: Request) -> dict[str, Any]:
        from .app import _json_body

        only_trusted(request)
        group = _group_of(name, await _json_body(request))
        return await changed(lambda known: account_changes.with_group(known, group), f"account group {group.name!r} saved",
                             (group.name, *group.browser, *group.code, *group.projects))

    @router.delete("/ui/api/accounts/groups/{name}", dependencies=writes)
    async def group_delete(name: str, request: Request) -> dict[str, Any]:
        only_trusted(request)
        return await changed(lambda known: account_changes.without_group(known, name), f"account group {name!r} removed",
                             (name,))

    @router.patch("/ui/api/accounts/{account_id}", dependencies=writes)
    async def account_patch(account_id: str, request: Request) -> dict[str, Any]:
        from .app import _json_body

        only_trusted(request)
        fields = _account_fields(await _json_body(request))
        if account_id == DEFAULT:
            raise InvalidRequest("the default account cannot be renamed or switched off")
        take_over = fields.pop("take_over", None)

        def edited(known: Accounts) -> Accounts:
            known = account_changes.edited(known, account_id, **fields)
            if take_over is None:
                return known
            return account_changes.taking_over(known, account_id) if take_over else replace(
                known, groups=tuple(g.without(account_id) for g in known.groups))

        def chrome_stays() -> list[str]:
            web = RUNTIMES._web.get(account_id)
            open_ = web is not None and web.started and fields.get("enabled") is False
            return ["it gets no new requests from now on; its Chrome stays open until qwen-proxy stops"] if open_ else []

        return await changed(edited, f"account {account_id} changed ({', '.join(sorted([*fields, *(['group'] if take_over is not None else [])]))})",
                             (account_id, str(fields.get("label"))), chrome_stays)

    @router.get("/ui/api/usage/estimate")
    async def usage_estimate(request: Request) -> dict[str, Any]:
        from .app import _trusted_caller

        try:
            found = await asyncio.to_thread(_estimates)
        except ConfigError:
            raise QwenError("the record of sends cannot be read; `qwen-proxy usage history` says why") from None
        rows = found["rows"]
        if not _trusted_caller(request, reads=True):
            rows = [row for row in rows if row["account"] == DEFAULT]
        return {**found, "since": _utc(found["since"]),
                "rows": [{**row, "period_start": _utc(row["period_start"])} for row in rows]}
