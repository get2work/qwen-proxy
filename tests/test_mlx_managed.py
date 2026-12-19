"""Real subprocess pipes and worker, fake venv/pip and mlx_vlm. No packages or weights downloaded."""

from __future__ import annotations

import asyncio
import os
import sys
import traceback
from pathlib import Path

import pytest

from qwen_proxy import mlx_managed as managed
from qwen_proxy import mlx_support
from qwen_proxy.mlx_managed import ManagedMLX
from qwen_proxy.settings import Settings

SMALL = "mlx-community/Qwen3.5-4B-4bit"
LARGE = "mlx-community/Qwen3.5-9B-4bit"

# The subprocess runs the actual standalone script, with only the hardware, venv and MLX faked.
_FAKE = r'''
import os, platform, runpy, sys, time
from pathlib import Path
from types import SimpleNamespace

phase, fail, slot = sys.argv[1:4]
sys.argv = sys.argv[4:]

def stall():
    Path('waiting').touch()
    time.sleep(30)

if fail in ('stall-' + phase, 'stall-' + phase + '-' + slot):
    stall()
if phase == fail:
    sys.exit('SECRET')
if phase == 'venv':
    (Path(slot) / 'bin').mkdir(parents=True, exist_ok=True)
    (Path(slot) / 'bin/python').touch()
    (Path(slot) / 'pyvenv.cfg').touch()
    sys.exit()
if phase == 'pip':
    sys.exit()
if fail == 'bad-version':
    print('{"ready":"SECRET"}', flush=True)
    sys.exit()

calls = 0
processor = object()
model = SimpleNamespace(config=object())

def load(repo, *, trust_remote_code):
    assert repo == sys.argv[1] and trust_remote_code is False
    os.write(1, b'noisy library\n')
    return model, processor

def template(p, config, messages, *, num_images, enable_thinking):
    assert config is model.config and p is processor
    assert num_images == 0 and enable_thinking is False
    system, user = messages
    assert system['role'] == 'system' and 'JSON' in system['content']
    assert user['role'] == 'user' and isinstance(user['content'], str)
    return 'template:' + user['content']

def generate(m, p, *, prompt, max_tokens, temperature, verbose, enable_thinking):
    global calls
    assert m is model and p is processor and prompt.startswith('template:')
    assert temperature == 0 and not verbose and not enable_thinking
    calls += 1
    if calls == 1:
        assert 0 < max_tokens <= 8
        if fail == 'warm-' + slot:
            raise RuntimeError('SECRET')
        return SimpleNamespace(text='{}')
    assert 0 < max_tokens <= 256
    text = prompt[9:]
    if text == 'stall':
        stall()
    if text == 'SECRET':
        raise RuntimeError(text)
    if text == 'oversize':
        os.write(1, b'noise')
        text = 'z' * 4097
    return SimpleNamespace(text=text)

sys.modules['mlx_vlm'] = SimpleNamespace(__version__='0.8.5' if slot == 'a' else '0.8.6',
                                        load=load, apply_chat_template=template, generate=generate)
sys.prefix = 'private'
sys.platform = 'darwin'
platform.machine = lambda: 'arm64'
runpy.run_path(sys.argv[0], run_name='__main__')
'''


@pytest.fixture
def fake(monkeypatch):
    root = managed.settings.config_file_path().parent / "mlx-vlm"
    calls, children = [], []
    real = asyncio.create_subprocess_exec
    monkeypatch.setattr(managed.mlx_worker, "supported", lambda: True)
    monkeypatch.setenv("PIP_EXTRA_INDEX_URL", "SECRET")
    monkeypatch.setenv("QWEN_PROXY_KEY", "SECRET")
    monkeypatch.setenv("HF_TOKEN", "SECRET")
    monkeypatch.setenv("PYTHONPATH", "SECRET")

    async def spawn(*args, **kwargs):
        assert kwargs["cwd"] == root and kwargs["start_new_session"]
        assert kwargs["stderr"] == asyncio.subprocess.DEVNULL
        assert "SECRET" not in str(kwargs["env"]) and kwargs["env"]["PIP_CONFIG_FILE"] == os.devnull
        assert args[1] == "-I" and not kwargs.get("shell")
        phase = args[3] if args[2] == "-m" else "worker"
        slot = Path(args[-1]).name if phase == "venv" else Path(args[0]).parent.parent.name
        assert slot in ("a", "b")
        if phase != "venv":
            assert Path(args[0]) == root / slot / "bin/python"
        if phase == "worker":
            assert Path(args[2]) == Path(managed.mlx_worker.__file__).resolve()
            assert args[3:] in ((SMALL,), (LARGE,))
        calls.append((phase, slot, args))
        # Never forward the original argv to the interpreter, even on a broken test.
        proc = await real(sys.executable, "-I", "-c", _FAKE, phase, spawn.fail, slot, *args[2:], **kwargs)
        children.append(proc)
        if spawn.fail == "during-spawn":
            spawn.entered.set()
            await spawn.release.wait()
        return proc

    spawn.entered, spawn.release = asyncio.Event(), asyncio.Event()
    spawn.fail, spawn.calls, spawn.children, spawn.root = "", calls, children, root
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    yield spawn
    for child in children:
        if child.returncode is None:
            child.kill()
            pytest.fail("managed child not reaped")


@pytest.mark.parametrize("system,machine,model", [
    ("win32", "arm64", SMALL), ("darwin", "x86_64", LARGE), ("linux", "arm64", SMALL),
    ("darwin", "arm64", "../SECRET"), ("darwin", "arm64", SMALL + "-other"),
])
async def test_gate_before_setup(monkeypatch, system, machine, model):
    async def no_child(*args, **kwargs):
        pytest.fail("unsupported platform or model reached subprocess setup")

    root = managed.settings.config_file_path().parent / "mlx-vlm"
    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_child)
    monkeypatch.setattr(managed.mlx_worker, "sys", type("Platform", (), {"platform": system}))
    monkeypatch.setattr(managed.mlx_worker.platform, "machine", lambda: machine)
    worker = ManagedMLX(model, True)
    with pytest.raises(RuntimeError) as exc:
        await worker.start()
    assert "SECRET" not in str(exc.value) and not root.exists()
    await worker.close()


@pytest.mark.parametrize("model", [SMALL, LARGE])
async def test_private_setup_and_persistent_text_only_worker(fake, model):
    worker = ManagedMLX(model, False)
    assert not fake.calls and worker.version is None
    try:
        await asyncio.gather(worker.start(), worker.start())
        assert worker.version == "0.8.5"
        assert [c[0] for c in fake.calls] == ["venv", "pip", "worker"]
        assert fake.calls[0][2] == (sys.executable, "-I", "-m", "venv", "--clear", str(fake.root / "a"))
        assert fake.calls[1][2][1:] == (
            "-I", "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-input", "--require-virtualenv",
            "install", "--index-url", "https://pypi.org/simple", "--only-binary=:all:", "mlx-vlm",
        )
        prompts = ['  {"a": 1}\n中文  ', 'review: "quoted"\n{}', 'plain text']
        assert await asyncio.gather(*(worker.complete(p) for p in prompts)) == prompts
        assert len(fake.calls) == 3
    finally:
        await worker.close()
        await worker.close()
    assert worker.version is None
    with pytest.raises(RuntimeError):
        await worker.complete("closed")


@pytest.mark.parametrize("failure", ["", "pip", "warm-b"])
async def test_weekly_update_commits_only_after_warmup(fake, failure):
    async def run(update):
        worker = ManagedMLX(SMALL, update)
        try:
            await worker.start()
            assert await worker.complete("{}") == "{}"
            return worker.version
        finally:
            await worker.close()

    assert await run(True) == await run(True) == "0.8.5"
    checked = fake.root / "checked"
    os.utime(checked, (1, 1))
    assert await run(False) == "0.8.5"
    assert [c[0] for c in fake.calls].count("pip") == 1
    fake.fail = failure
    expected = "0.8.5" if failure else "0.8.6"
    assert await run(True) == await run(True) == expected
    installs = [c for c in fake.calls if c[0] == "pip"]
    assert [c[1] for c in installs] == ["a", "b"]
    assert installs[-1][2][-2:] == ("--upgrade", "mlx-vlm")
    assert (fake.root / "current").read_text() == ("a" if failure else "b")


@pytest.fixture
async def upgrade(fake):
    worker = ManagedMLX(SMALL, False)
    await worker.start()
    await worker.close()
    os.utime(fake.root / "checked", (1, 1))
    fake.calls.clear()
    try:
        yield mlx_support.MLX
    finally:
        await asyncio.wait_for(mlx_support.MLX.close(), 3)


@pytest.mark.parametrize("failure", ["stall-pip", "stall-worker-b", "stall-worker"])
async def test_stalled_upgrade_reserves_time_for_current_slot(fake, upgrade, monkeypatch, failure):
    monkeypatch.setattr(mlx_support, "_START_TIMEOUT", 2)
    fake.fail = failure
    upgrade.start(Settings(mlx_mode="managed", mlx_auto_update=True))
    await asyncio.wait_for(upgrade._starting, 4)
    assert (fake.root / "waiting").exists()
    assert (fake.root / "current").read_text() == "a"
    assert fake.calls[-1][:2] == ("worker", "a")
    assert all(p.returncode is not None for p in fake.children[:-1])
    status = upgrade.snapshot()
    if failure == "stall-worker":  # even the previous slot hangs
        assert status["state"] == "unavailable" and fake.children[-1].returncode is not None
    else:
        assert (status["state"], status["version"]) == ("ready", "0.8.5")
        assert await upgrade.suggest("next") == "next"


@pytest.mark.parametrize("shutdown", [False, True])
async def test_cancel_upgrade_never_warms_current_slot(fake, upgrade, shutdown):
    async def waiting():
        while not (fake.root / "waiting").exists():
            await asyncio.sleep(0.01)

    fake.fail = "stall-pip"
    upgrade.start(Settings(mlx_mode="managed", mlx_auto_update=True))
    starting = upgrade._starting
    await asyncio.wait_for(waiting(), 5)
    if shutdown:
        await asyncio.wait_for(upgrade.close(), 3)
        assert upgrade.snapshot()["state"] == "off"
    else:
        starting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(starting, 3)
    assert starting.cancelled()
    assert [c[:2] for c in fake.calls] == [("venv", "b"), ("pip", "b")]
    assert (fake.root / "current").read_text() == "a"
    assert all(p.returncode is not None for p in fake.children)


@pytest.mark.parametrize("failure", ["venv", "pip", "warm-a", "bad-version", "SECRET", "oversize"])
async def test_sanitized_failure_reaps_child(fake, failure):
    worker = ManagedMLX(SMALL, False)
    fake.fail = failure
    if failure in ("SECRET", "oversize"):
        await worker.start()
        with pytest.raises(RuntimeError) as exc:
            await worker.complete(failure)
    else:
        with pytest.raises(RuntimeError) as exc:
            await worker.start()
    assert "SECRET" not in "".join(traceback.format_exception(exc.value))
    assert worker.version is None and fake.children[-1].returncode is not None
    await worker.close()


@pytest.mark.parametrize("phase", ["venv", "pip", "worker", "inference", "during-spawn"])
async def test_cancel_reaps_even_during_spawn(fake, phase):
    worker = ManagedMLX(SMALL, True)
    if phase == "inference":
        await worker.start()
        task = asyncio.create_task(worker.complete("stall"))
    else:
        fake.fail = phase if phase == "during-spawn" else "stall-" + phase
        task = asyncio.create_task(worker.start())

    async def waiting():
        while not (fake.root / "waiting").exists() and not fake.entered.is_set():
            if task.done():
                await task
                pytest.fail("child didn't stall")
            await asyncio.sleep(0.01)

    await asyncio.wait_for(waiting(), 5)
    task.cancel()
    await asyncio.sleep(0)
    if phase == "during-spawn":
        task.cancel()  # shutdown races an earlier timeout
        await asyncio.sleep(0)
    fake.release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert worker.version is None and fake.children[-1].returncode is not None
    if phase == "inference":
        await worker.start()
        assert await worker.complete("next") == "next"
    await asyncio.gather(worker.close(), worker.close())


async def test_no_clear_of_unmanaged_venv(fake):
    slot = fake.root / "a"
    slot.mkdir(parents=True)
    (slot / "pyvenv.cfg").touch()
    worker = ManagedMLX(SMALL, False)
    try:
        with pytest.raises(RuntimeError):
            await worker.start()
        assert not fake.calls
    finally:
        await worker.close()
