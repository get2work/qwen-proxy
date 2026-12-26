"""Desktop commands from the dashboard. Only the tray worker reads the OS or holds an install offer."""

from __future__ import annotations

import json
import re
import secrets
import subprocess
import time
from dataclasses import dataclass
from typing import Any

from . import restarting, settings, tray_install

__all__ = ["Question", "question", "valid", "Desktop"]

_CHECK = "Check for updates to get an offer from the app."
_EXPIRED = "The update offer expired or changed. Check for updates again."


def _hex(value: object, size: int = 32) -> bool:
    return isinstance(value, str) and len(value) == size and re.fullmatch("[0-9a-f]+", value) is not None


def valid(action: str, fields: dict) -> bool:
    if action == "login":
        return (fields.keys() == {"enabled", "revision"} and type(fields["enabled"]) is bool
                and _hex(fields["revision"]))
    if action == "install":
        return (fields.keys() == {"confirm", "offer", "sha"} and fields["confirm"] is True
                and _hex(fields["offer"]) and _hex(fields["sha"], 40))
    return action in ("status", "check") and not fields


@dataclass(frozen=True)
class Question:
    proc: subprocess.Popen[bytes]
    tag: str
    at: float
    action: str
    fields: dict

    def fresh(self) -> bool:
        return 0 <= time.monotonic() - self.at < 8  # Less than restarting.ANSWER_SECONDS, including a slow write.

    def answer(self, **result: Any) -> bool:
        line = json.dumps({"tag": self.tag, "result": result}).encode("ascii") + b"\n"
        pipe = self.proc.stdin
        if pipe is None:
            return False
        try:
            pipe.write(line)
            pipe.flush()
            return True
        except (OSError, ValueError):
            return False


def question(proc: subprocess.Popen[bytes], line: bytes) -> Question | None:
    body = restarting._message(line)
    if body.keys() != {"desktop", "tag", "at", "fields"}:
        return None
    if (not _hex(body["tag"]) or type(body["at"]) is not float or not isinstance(body["fields"], dict)
            or not valid(body["desktop"], body["fields"])):
        return None
    return Question(proc, body["tag"], body["at"], body["desktop"], body["fields"])


class Desktop:
    def __init__(self) -> None:
        self.login: bool | None = None
        self.revision: str | None = None
        self.owner = None
        self.revoke()

    def revoke(self, message: str = _CHECK) -> None:
        self.offer = None
        self.token = None
        self.message = message

    def _read_login(self) -> None:
        try:
            login = tray_install.login_enabled()
        except Exception:
            login = None
        if login is not self.login or self.revision is None:
            self.login = login
            self.revision = None if login is None else secrets.token_hex(16)

    def _change(self, request: Question) -> str | None:
        desired = request.fields["enabled"]
        if self.revision != request.fields["revision"] or self.login is desired:
            return "changed"
        if not request.fresh() or request.proc.poll() is not None:
            return "busy"
        self.revision = None
        try:
            tray_install.set_login(desired)
        except Exception:
            return "login_failed"
        finally:
            self._read_login()
        return None if self.login is desired else "login_failed"

    def _check(self) -> None:
        from . import tray_update, updates

        self.revoke("Could not check for updates. Try again later.")
        sha = tray_update.candidate()
        status = updates.UPDATES.status(settings.load_settings())
        if not status["enabled"]:
            self.message = "Update checks are disabled in Settings."
        elif status["error"]:
            return
        elif sha and tray_update._pending and tray_update._pending.sha == sha:
            self.offer = tray_update._pending
            self.token = secrets.token_hex(16)
            self.message = "An update is available from get2work/qwen-proxy."
        elif status["behind"] == 0:
            self.message = "Qwen Proxy is up to date."
        elif status["behind"] is None:
            self.message = "Cannot compare updates: installed commit unknown."
        else:
            self.message = "Update available. This installation needs a manual update."

    def _current(self) -> dict | None:
        from . import tray_update, updates

        offer = self.offer
        if offer is not None:
            try:
                if offer is tray_update._pending and offer == tray_update._offer(settings.load_settings()):
                    return {"offer": self.token, "sha": offer.sha, "installed": offer.installed.commit,
                            "expires": updates.UPDATES.checked_at + tray_update._CONFIRM_SECONDS}
            except Exception:
                pass
            self.revoke(_EXPIRED)
        return None

    def _install(self, process: Any, request: Question) -> bool:
        from . import tray_update

        offer = self._current()
        if not offer or any(offer[key] != request.fields[key] for key in ("sha", "offer")):
            request.answer(error="expired")
            return False
        if not request.fresh() or process.status().state != "running" or process._proc is not request.proc:
            request.answer(error="busy")
            return False
        self.revoke("Update failed. Check the installation and make sure no installer is still running before retrying.")
        if not request.answer(accepted=True):  # Before the installer stops this very server.
            return False
        try:
            tray_update.install(process, offer["sha"])
            process.close()
        except Exception:
            return False
        return True

    def run(self, process: Any, request: Question) -> bool:
        """On the serial worker. True only for a verified installation ready to relaunch."""
        if (not request.fresh() or process.status().state != "running" or process._proc is not request.proc):
            request.answer(error="busy")
            return False
        if self.owner is not request.proc:
            self.owner = request.proc
            self.revision = None
            if self.offer:
                self.revoke()
        if request.action == "install":
            return self._install(process, request)
        if request.action == "check":
            self._check()
        self._read_login()
        if request.action == "login" and (error := self._change(request)):
            request.answer(error=error)
            return False
        offer = self._current()
        request.answer(login={"enabled": self.login, "revision": self.revision,
                              "message": "Cannot read Launch at Login." if self.login is None else None},
                       update={"message": self.message, "offer": offer})
        return False
