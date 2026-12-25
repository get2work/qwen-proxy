"""One object per Qwen account with everything the running proxy keeps for it.

Public API: DefaultWeb, WebAccount, NoWeb, DefaultCode, CodeRuntime, DEFAULT_WEB, DEFAULT_CODE, Chosen, Runtimes,
RUNTIMES, web_of, not_for_this_caller.

Limits, captchas, log-ins, pacing, chat reuse and projects belong to one Qwen login, so each added account has its own
instance of every class that keeps them. The default account's are the module-level objects (``usage.USAGE``,
``captcha.CAPTCHA``, ``code.router.CODE``, ...), read at use because tests and older callers replace or use them by name.

:meth:`Runtimes.choose` picks the accounts of one request. It never answers with another account than the one asked for.
:meth:`Runtimes.of_group` picks them from a group (``accounts.Group``), and never one outside it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import accounts, rotation
from .accounts import BROWSER, CODE, Accounts, BrowserAccount, CodeAccount, Group
from .errors import (
    AccountDisabled,
    AccountError,
    AccountForbidden,
    AccountNotSignedIn,
    ConfigError,
    InvalidRequest,
    QwenError,
    UnknownAccount,
)

if TYPE_CHECKING:
    from .account import AccountState
    from .captcha import CaptchaState
    from .chat_cache import ChatCache
    from .client import QwenClient
    from .code.login_flow import LoginFlow
    from .code.router import CodeRoute
    from .concurrency import TurnLimiter
    from .contracts import Transport
    from .model_info import LiveModels
    from .projects import ProjectRegistry
    from .relogin import ReloginState
    from .usage import UsageState

__all__ = [
    "DefaultWeb", "WebAccount", "NoWeb", "DefaultCode", "CodeRuntime", "DEFAULT_WEB", "DEFAULT_CODE", "Chosen", "Runtimes",
    "RUNTIMES", "web_of", "not_for_this_caller",
]

log = logging.getLogger(__name__)

CONFIRM_AGAIN = 60.0  # after Qwen did not say whose a Qwen Code login is, turns go on unverified for this long


class DefaultWeb:
    """The web login the proxy always had. ``id`` None: its chats and projects keep the identity they were stored with."""

    id: str | None = None
    label = accounts.DEFAULT
    profile = None  # QWEN_BROWSER_PROFILE

    @property
    def signing_in(self) -> bool:
        from .signin import SIGNINS

        return SIGNINS.waits(accounts.DEFAULT)

    def check_usable(self) -> None:
        """Its requests go on while somebody signs in, as they do when nobody is signed in."""

    @property
    def usage(self) -> UsageState:
        from . import usage

        return usage.USAGE

    @property
    def captcha(self) -> CaptchaState:
        from . import captcha

        return captcha.CAPTCHA

    @property
    def relogin(self) -> ReloginState:
        from . import relogin

        return relogin.RELOGIN

    @property
    def switches(self) -> AccountState:
        from . import account

        return account.ACCOUNT

    @property
    def live(self) -> LiveModels:
        from . import model_info

        return model_info.LIVE

    @property
    def turns(self) -> TurnLimiter:
        from . import concurrency

        return concurrency.TURNS

    @property
    def cache(self) -> ChatCache:
        from . import chat_cache

        return chat_cache.CACHE

    @property
    def projects(self) -> ProjectRegistry:
        from . import projects

        return projects.PROJECTS

    def watches_login(self) -> bool:
        """Its login only matters to the added accounts, which must not have the same one."""
        return accounts.configured()

    async def check_login(self, email: str) -> int:
        from .code.auth import _in_thread

        return await _in_thread(accounts.note_default_login, email)  # to its end: a later login must be noted later

    async def login_token(self, transport: Transport) -> str | None:
        from .usage import login_token

        return await login_token(transport)


def new_limiter() -> TurnLimiter:
    from .concurrency import TurnLimiter

    return TurnLimiter()


class _Own:
    """The state one added account has to itself."""

    def __init__(self) -> None:
        from .account import AccountState
        from .captcha import CaptchaState
        from .chat_cache import ChatCache
        from .model_info import LiveModels
        from .projects import ProjectRegistry
        from .usage import UsageState

        self.usage = UsageState()
        self.captcha = CaptchaState()
        self.switches = AccountState()
        self.live = LiveModels()
        self.turns = new_limiter()
        self.cache = ChatCache(live=self.live)
        self.projects = ProjectRegistry()

    async def login_token(self, transport: Transport) -> str | None:
        """None: QWEN_API_KEY is the default account's login."""
        return None


class WebAccount(_Own):
    """An added browser account while the proxy runs. Its Chrome is attached or started at the first request."""

    def __init__(self, config: BrowserAccount) -> None:
        from .relogin import ReloginState

        super().__init__()
        self.config = config
        self.id: str = config.id
        self.profile = config.path
        self.relogin = ReloginState(path=accounts.account_dir(config.id) / "relogin_state.json")
        self._client: QwenClient | None = None
        self.unread = False  # started for a turn that moves or a sign-in: what a first use reads is still to come
        self.leaving = False  # it is being removed: nothing begins there any more

    @property
    def label(self) -> str:
        return self.config.label

    @property
    def started(self) -> bool:
        return self._client is not None

    @property
    def signing_in(self) -> bool:
        """Whether somebody is being waited for to sign in in its Chrome."""
        from .signin import SIGNINS

        return SIGNINS.waits(self.id)

    def check_usable(self) -> None:
        """Raise an AccountError while nothing may use its Chrome: a request would open tabs next to the one in which somebody
        signs in, or start the Chrome of an account that is just removed."""
        if self.leaving:
            raise UnknownAccount(f"account {self.label} was removed")
        if self.signing_in and self.switches.logged_in is not True:
            error = AccountNotSignedIn(f"account {self.label} is being signed in right now, so nothing was sent; try again when that "
                                       "is done")
            error.said = "is being signed in"
            raise error

    def client(self) -> QwenClient:
        """The account's client, created at its first use; the browser itself waits for the first request."""
        if self._client is None:
            if self.leaving:
                self.check_usable()
            from .browser import BrowserTransport
            from .client import QwenClient
            from .settings import get_settings

            transport = BrowserTransport(get_settings(), port=self.config.port, account=self)
            self._client = QwenClient(transport, account=self)
        return self._client

    def watches_login(self) -> bool:
        return True

    async def check_login(self, email: str) -> int:
        from .code.auth import _in_thread
        from .server.eventlog import set_account_secrets

        set_account_secrets(self.id, [email])
        version = await _in_thread(accounts.check_login, self.config, email)  # it can wait for another process
        self.relogin.email = email.strip().lower()
        self.switches.logged_in = True
        return version

    async def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.close()

    def health(self) -> dict[str, Any]:
        return {
            "id": self.id, "label": self.label, "enabled": self.config.enabled, "started": self.started,
            "logged_in": self.switches.logged_in, "login_problem": self.switches.login_problem, "captcha": dict(self.captcha.snapshot()),
            "login": self.relogin.snapshot(), "chat_reuse": self.cache.health(), "concurrency": self.turns.health(),
            "account": self.switches.health(), "usage": self.usage.health(),
        }


class NoWeb(_Own):
    """What a Qwen Code account without a linked browser account knows of the web route: nothing."""

    id = None


class DefaultCode:
    """The Qwen Code login the proxy always had."""

    id: str | None = None
    label = accounts.DEFAULT

    @property
    def route(self) -> CodeRoute:
        from .code import router

        return router.CODE

    @property
    def flow(self) -> LoginFlow:
        from .code import login_flow

        return login_flow.LOGIN


class CodeRuntime:
    """An added Qwen Code account while the proxy runs. ``web``: its linked browser account, which the route sees only
    once :meth:`confirm` found the same Qwen login on both: until then its weekly limit and projects are unknown."""

    def __init__(self, config: CodeAccount, web: WebAccount | None) -> None:
        from .code.auth import CodeAuth
        from .code.login_flow import LoginFlow
        from .code.router import CodeRoute

        self.config = config
        self.id: str = config.id
        auth = CodeAuth(path=config.path, hint=f"sign in on the dashboard's Accounts page or run `qwen-proxy accounts login {config.id}`", seen=self._seen)
        self._alone = NoWeb()
        self._own_captcha = self._alone.captcha
        self.route = CodeRoute(auth, web=self._alone, account=config.id)
        self.flow = LoginFlow(auth, port=0)
        self._who: tuple[str, str] | None = None  # (access token, the email Qwen said it is)
        self._checked: tuple[str, int, str | None] | None = None  # (token, logins_version(), linked id) that passed
        self._confirmed: bool | None = None       # None: not asked since the start
        self._failed_token: str | None = None
        self._retry_at = 0.0
        self._confirming = asyncio.Lock()
        self.link(web)

    def link(self, web: WebAccount | None) -> None:
        """The linked browser account, which can be enabled or disabled while the proxy runs."""
        self._linked = web
        # Port 0: never the default account's Chrome, where another login would approve the code.
        self.flow.port = web.config.port if web is not None else 0
        self._show()

    def _show(self) -> None:
        web = self._linked
        self.route.web = web if web is not None and self.sees_web else self._alone
        # Whether its tab is blocked says nothing about a login, and QWEN_CODE_MODE=fallback needs it.
        self._alone.captcha = web.captcha if web is not None else self._own_captcha

    @property
    def sees_web(self) -> bool:
        return bool(self._confirmed and self._linked is not None and self._checked is not None
                    and self._checked[2] == self._linked.id)

    @property
    def confirmed(self) -> bool:
        """Whether Qwen said at the last :meth:`confirm` that the login is this account's."""
        return bool(self._confirmed)

    async def confirm(self) -> None:
        """Whose login this is, asked from Qwen once per access token, before a turn that may go to Qwen Code: an
        AccountError when it is not this account's. When Qwen does not say, the account goes on as unverified."""
        from .code.auth import _in_thread
        from .server.eventlog import set_account_secrets

        auth = self.route.auth
        async with self._confirming:
            linked = self._linked.id if self._linked is not None else None
            try:
                if auth.load() is None:
                    self._set(None)
                    return
                token = await auth.access_token()
                if self._checked == (token, accounts.logins_version(), linked):
                    return
                if self._who is None or self._who[0] != token:
                    self._set(False)
                    if self._failed_token == token and time.monotonic() < self._retry_at:
                        return
                    email = str((await auth.userinfo()).get("email") or "").strip()
                    if not email:
                        raise QwenError("Qwen did not say")
                    self._who = (token, email)
            except QwenError as exc:  # a login that is gone: the turn itself says so
                self._set(False)
                self._failed_token, self._retry_at = _token_of(auth), time.monotonic() + CONFIRM_AGAIN
                log.warning("account %s: could not check whose Qwen Code login it is (%s); its linked browser account's "
                            "weekly limit and projects are not used until that works", self.label, exc.message)
                return
            set_account_secrets(self.id, [self._who[1]])
            try:
                version = await _in_thread(accounts.check_login, self.config, self._who[1])
            except AccountError:
                self._set(False)
                raise
            self._checked = (token, version, linked)
            self._set(True)

    def _set(self, confirmed: bool | None) -> None:
        self._confirmed = confirmed
        if not confirmed:
            self._checked = None
        self._show()

    @property
    def label(self) -> str:
        return self.config.label

    def _seen(self, access: str, refresh: str) -> None:
        from .server.eventlog import set_account_secrets

        set_account_secrets(self.id, [access, refresh])

    async def close(self) -> None:
        await self.flow.close()
        await self.route.close()

    def health(self) -> dict[str, Any]:
        verified = self._confirmed if self._confirmed is not None else accounts.verified(self.id)
        return {"id": self.id, "label": self.label, "enabled": self.config.enabled, "browser": self.config.browser,
                "verified": verified, **self.route.snapshot()}


def _token_of(auth: Any) -> str | None:
    credentials = auth.load()
    return credentials.access_token if credentials is not None else None


DEFAULT_WEB = DefaultWeb()
DEFAULT_CODE = DefaultCode()


def web_of(backend: Any) -> DefaultWeb | WebAccount:
    """The account a ChatBackend works for; a backend that names none (tests) is the default account's."""
    return getattr(backend, "account", None) or DEFAULT_WEB


def not_for_this_caller() -> AccountForbidden:
    """The one answer a caller that may not choose an account gets about groups: it says nothing about which there are."""
    return AccountForbidden("this request needs an account or a group that only a client on this computer or a trusted "
                            "WireGuard peer may use")


@dataclass(frozen=True)
class Chosen:
    """The accounts of one request. ``web`` None: a Qwen Code account without a (usable) browser account was named.
    ``code`` None: the browser account has no Qwen Code account. ``group``: the group they were picked from.
    ``only_default``: the caller may use no other account of the group, nor know of it. ``known``: the file it is from."""

    web: DefaultWeb | WebAccount | None
    code: DefaultCode | CodeRuntime | None
    label: str = accounts.DEFAULT
    group: Group | None = None
    only_default: bool = False
    known: Accounts | None = None

    @property
    def is_default(self) -> bool:
        return self.web is DEFAULT_WEB and self.code is DEFAULT_CODE

    @property
    def code_sees_web(self) -> bool:
        """Whether the web account is the one with the Qwen Code account's login: only then its weekly limit and projects
        are that account's. In a group the two first accounts can be different logins."""
        if isinstance(self.code, CodeRuntime):
            return self.code.sees_web and self.code._linked is self.web
        return self.web is DEFAULT_WEB

    def no_web(self) -> AccountError:
        if self.only_default:
            return not_for_this_caller()
        if self.group is not None:
            if self.group.browser:
                return AccountDisabled(f"every browser account of group {self.group.name} is disabled; "
                                       "`qwen-proxy accounts enable ID`")
            return AccountError(f"group {self.group.name} has no browser account, and this request needs the web chat; "
                                "`qwen-proxy accounts group use` sets its accounts")
        return AccountError(f"account {self.label} is a Qwen Code account without an enabled browser account linked to "
                            "it, and this request needs the web chat; a code/<model> id goes to Qwen Code")

    def no_code(self, model: str) -> QwenError:
        if self.only_default:
            return not_for_this_caller()
        if self.group is not None:
            if self.group.code:
                return AccountDisabled(f"{model}: every Qwen Code account of group {self.group.name} is disabled")
            return InvalidRequest(f"{model}: group {self.group.name} has no Qwen Code account")
        return InvalidRequest(f"{model}: account {self.label} has no enabled Qwen Code account linked to it")


class Runtimes:
    """The added accounts in use, each created when a request first needs it."""

    def __init__(self) -> None:
        self._web: dict[str, WebAccount] = {}
        self._code: dict[str, CodeRuntime] = {}
        self._replaced: list[CodeRuntime] = []  # a turn may still use one; closed at the shutdown

    def clear(self) -> None:
        """Forget every account without closing it (tests)."""
        self._web.clear()
        self._code.clear()
        self._replaced.clear()

    async def close(self) -> None:
        """Server shutdown: also ends every Chrome the proxy started, and no other."""
        running: list[WebAccount | CodeRuntime] = [*self._code.values(), *self._replaced, *self._web.values()]
        self.clear()

        async def close(runtime: WebAccount | CodeRuntime) -> None:
            try:
                await runtime.close()
            except Exception as exc:  # the others must still close
                log.warning("closing account %s failed: %s", runtime.label, exc)

        await asyncio.gather(*map(close, running))  # together: each can take seconds, and the shutdown is short

    def web(self, config: BrowserAccount) -> WebAccount:
        runtime = self._web.get(config.id)
        if runtime is None:
            runtime = self._web[config.id] = WebAccount(config)
        runtime.config = config  # a new label
        return runtime

    def running_code(self, config: CodeAccount) -> CodeRuntime | None:
        """The one there is for this account, unless accounts.json names another credentials file now (a hand edit): it would go on
        with the login of the old file, and delete that one."""
        runtime = self._code.get(config.id)
        return runtime if runtime is not None and runtime.route.auth.path == config.path else None

    def code(self, config: CodeAccount, web: WebAccount | None) -> CodeRuntime:
        runtime = self.running_code(config)
        if runtime is None:
            if (old := self._code.get(config.id)) is not None:
                self._replaced.append(old)
            runtime = self._code[config.id] = CodeRuntime(config, web)
        runtime.config = config
        runtime.link(web)
        return runtime

    def drop(self, account_id: str) -> None:
        """Forget an account that was removed and closed."""
        gone = self._web.pop(account_id, None)
        self._code.pop(account_id, None)
        for code in self._code.values():
            if gone is not None and code._linked is gone:
                code.link(None)

    def choose(self, name: str | None, *, owner: str | None = None) -> Chosen:
        """The accounts for a request that names ``name`` (an id or label; None: the default account), and whose chat
        belongs to the account ``owner``. An AccountError when that account cannot take it."""
        if owner is None and (name is None or name.strip().casefold() == accounts.DEFAULT):
            return Chosen(DEFAULT_WEB, DEFAULT_CODE)
        try:
            known = accounts.load()
        except ConfigError as exc:
            raise accounts.unreadable("the added accounts cannot be used", exc) from None
        config = known.enabled(owner if owner is not None else str(name))
        if isinstance(config, BrowserAccount):
            web = self.web(config)
            linked = next((c for c in known.code if c.browser == config.id and c.enabled), None)
            return Chosen(web, self.code(linked, web) if linked is not None else None, config.label)
        code = self._code_of(config, known)
        return Chosen(code._linked, code, config.label)

    def _code_of(self, config: CodeAccount, known: Accounts) -> CodeRuntime:
        partner = next((b for b in known.browser if b.id == config.browser and b.enabled), None)
        return self.code(config, self.web(partner) if partner is not None else None)

    def of_group(self, known: Accounts, group: Group, *, only_default: bool = False) -> Chosen:
        """The accounts a request of ``group`` runs on: the first enabled one of each of its lists, or None.
        ``only_default``: for a caller that may use no other account than the default one."""
        def of(kind: str, default: Any, runtime: Any) -> Any:
            found = rotation.first(m for m in rotation.members(known, group, kind)
                                   if not only_default or m.id == accounts.DEFAULT)
            if found is None:
                return None
            return default if found.id == accounts.DEFAULT else runtime(known.find(found.id))

        return Chosen(of(BROWSER, DEFAULT_WEB, self.web), of(CODE, DEFAULT_CODE, lambda c: self._code_of(c, known)),
                      group.name, group, only_default, known)

    def health(self) -> dict[str, Any] | None:
        """``/health.accounts``: None without added accounts. Nothing is started or asked for it."""
        try:
            known = accounts.load()
        except ConfigError as exc:
            return {"error": str(exc).replace(str(accounts.accounts_path()), "accounts.json"), BROWSER: [], CODE: []}
        if not known:
            return None
        rows: dict[str, Any] = {BROWSER: [], CODE: []}
        for config in known:
            runtime = self._web.get(config.id) if isinstance(config, BrowserAccount) else self.running_code(config)
            if runtime is not None:
                runtime.config = config
                rows[config.kind].append(runtime.health())
                continue
            row: dict[str, Any] = {"id": config.id, "label": config.label, "enabled": config.enabled}
            row |= ({"started": False} if config.kind == BROWSER
                    else {"browser": config.browser, "verified": accounts.verified(config.id)})
            rows[config.kind].append(row)
        return rows


RUNTIMES = Runtimes()
