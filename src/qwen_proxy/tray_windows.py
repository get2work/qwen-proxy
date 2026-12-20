"""Per-user Windows Shell links. Only set_login(True) adds a Startup item."""

from __future__ import annotations

import ctypes
import hashlib
import io
import os
import re
import stat
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

__all__ = ["install", "uninstall", "login_enabled", "set_login"]

_PROGRAMS = "a77f5d77-2e2b-44c3-a6a2-aba601054a51"
_STARTUP = "b97d20bb-f46a-4c97-ba10-5e3608430854"
_LOCAL_APP_DATA = "f1b32785-6fba-4fcf-9d55-7b8e7f157091"
_SYSTEM = "1ac14e77-02e7-4e5d-b744-2eb1ae5198b7"
_NAME = "Qwen Proxy.lnk"
_DESCRIPTION = "Qwen Proxy notification area (qwen_proxy.tray)"
_ARGUMENTS = "-I -m qwen_proxy.tray"
_ICON_NAME = re.compile(r"tray-[0-9a-f]{24}\.ico")


def _folder(folder_id: str) -> Path:
    # KF_FLAG_DONT_VERIFY: querying login state must not create any folders.
    path = ctypes.c_wchar_p()
    try:
        ctypes.oledll.shell32.SHGetKnownFolderPath(UUID(folder_id).bytes_le, 0x4000, None, ctypes.byref(path))
        return Path(path.value)
    finally:
        ctypes.windll.ole32.CoTaskMemFree(path)


@contextmanager
def _shell_link():
    """IShellLinkW + IPersistFile, on the calling thread (including tray callbacks)."""
    ole = ctypes.oledll.ole32
    link, file = ctypes.c_void_p(), ctypes.c_void_p()
    release = ctypes.WINFUNCTYPE(ctypes.c_ulong)(2, "Release")
    try:
        ole.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    except OSError as exc:
        if exc.winerror != -2147417850:  # RPC_E_CHANGED_MODE: already in an MTA
            raise
        initialized = False
    else:
        initialized = True
    try:
        clsid = UUID("00021401-0000-0000-c000-000000000046").bytes_le
        iid = UUID("000214f9-0000-0000-c000-000000000046").bytes_le
        persist = UUID("0000010b-0000-0000-c000-000000000046").bytes_le
        ole.CoCreateInstance(clsid, None, 1, iid, ctypes.byref(link))
        query = _method(0, "QueryInterface", ctypes.c_void_p, ctypes.c_void_p)
        query(link, persist, ctypes.byref(file))
        yield link, file
    finally:
        if file:
            release(file)
        if link:
            release(link)
        if initialized:
            ctypes.windll.ole32.CoUninitialize()


def _method(index, name, *types):
    # ctypes' COM form takes the vtable slot and supplies the implicit 'this'.
    return ctypes.WINFUNCTYPE(ctypes.HRESULT, *types)(index, name)


@dataclass(frozen=True)
class _Shortcut:
    target: Path
    cwd: Path
    icon: Path
    description: str = _DESCRIPTION
    arguments: str = _ARGUMENTS

    def save(self, path: Path) -> None:
        text, number = ctypes.c_wchar_p, ctypes.c_int
        with _shell_link() as (link, file):
            _method(20, "SetPath", text)(link, str(self.target))
            _method(7, "SetDescription", text)(link, self.description)
            _method(9, "SetWorkingDirectory", text)(link, str(self.cwd))
            _method(11, "SetArguments", text)(link, self.arguments)
            _method(17, "SetIconLocation", text, number)(link, str(self.icon), 0)
            _method(6, "Save", text, number)(file, str(path), 1)


def _read(path: Path) -> _Shortcut:
    text, number = ctypes.c_wchar_p, ctypes.c_int
    with _shell_link() as (link, file):
        _method(5, "Load", text, number)(file, str(path), 0)
        buf = ctypes.create_unicode_buffer(32768)

        def get(slot: int, name: str) -> str:
            _method(slot, name, text, number)(link, buf, len(buf))
            return buf.value

        # SLGP_RAWPATH: don't ask the Shell to locate or repair a missing target.
        _method(3, "GetPath", text, number, ctypes.c_void_p, number)(link, buf, len(buf), None, 4)
        target = Path(buf.value)
        _method(16, "GetIconLocation", text, number, ctypes.c_void_p)(link, buf, len(buf), ctypes.byref(number()))
        icon = Path(buf.value)
        return _Shortcut(target, Path(get(8, "GetWorkingDirectory")), icon,
                         get(6, "GetDescription"), get(10, "GetArguments"))


def _redirected(path: Path) -> bool:
    # is_symlink() alone misses directory junctions.
    try:
        return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except FileNotFoundError:
        return False


def _owned(path: Path) -> _Shortcut | None:
    if _redirected(path) or not path.is_file():
        return None
    try:
        shortcut = _read(path)
    except OSError:
        return None
    if (shortcut.description == _DESCRIPTION and shortcut.arguments == _ARGUMENTS
            and shortcut.target.name.lower() == "pythonw.exe"):
        return shortcut
    return None


def _icon_name(data: bytes) -> str:
    # Also lets uninstall recognise old artwork without importing Pillow.
    return f"tray-{hashlib.sha256(data).hexdigest()[:24]}.ico"


def _icon() -> Path:
    from .tray_icon import image

    buffer = io.BytesIO()
    image("running", 1024).save(buffer, format="ICO")
    data = buffer.getvalue()
    path = _folder(_LOCAL_APP_DATA) / "Qwen Proxy" / _icon_name(data)
    if _redirected(path.parent):
        raise FileExistsError(f"Refusing to follow an icon folder link: {path.parent}")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as handle:
            handle.write(data)
    except FileExistsError:
        if _redirected(path) or path.stat().st_size != len(data) or path.read_bytes() != data:
            raise
    return path


def _create(path: Path) -> _Shortcut:
    target = Path(sys.executable).with_name("pythonw.exe")
    if not target.is_file():
        raise FileNotFoundError(f"Cannot find the windowless Python interpreter: {target}")
    old = _owned(path)
    if old is None and os.path.lexists(path):
        raise FileExistsError(f"Not a Qwen Proxy shortcut: {path}")
    # Do not inherit the installer's cwd (settings also reads .env from its parents).
    shortcut = _Shortcut(target, _folder(_SYSTEM), _icon())
    _publish(path, shortcut, old)
    return shortcut


def _publish(path: Path, shortcut: _Shortcut, old: _Shortcut | None) -> None:
    if shortcut == old:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as handle:
        tmp = Path(handle.name)
    try:
        shortcut.save(tmp)
        if _read(tmp) != shortcut:
            raise OSError(f"Windows did not preserve the shortcut paths: {path}")
        if old is None:
            tmp.rename(path)  # On Windows this fails rather than replacing a new arrival.
        elif _owned(path) == old:
            tmp.replace(path)
        else:
            raise FileExistsError(f"Shortcut changed during installation: {path}")
    finally:
        tmp.unlink(missing_ok=True)


def install() -> Path:
    path = _folder(_PROGRAMS) / _NAME
    shortcut = _create(path)
    startup = _folder(_STARTUP) / _NAME
    old = _owned(startup)
    if old is not None:
        _publish(startup, shortcut, old)
    return path


def login_enabled() -> bool:
    """Whether our Startup shortcut is present. Windows policy can still disable it."""
    return _owned(_folder(_STARTUP) / _NAME) is not None


def set_login(enabled: bool) -> None:
    path = _folder(_STARTUP) / _NAME
    if enabled:
        _create(path)
    elif _owned(path):
        path.unlink()


def uninstall() -> Path:
    path = _folder(_PROGRAMS) / _NAME
    set_login(False)
    if _owned(path):
        path.unlink()
    folder = _folder(_LOCAL_APP_DATA) / "Qwen Proxy"
    if not _redirected(folder):
        for icon in folder.glob("tray-*.ico"):
            if not _ICON_NAME.fullmatch(icon.name) or _redirected(icon) or not icon.is_file():
                continue
            if icon.name == _icon_name(icon.read_bytes()):
                icon.unlink()
    return path
