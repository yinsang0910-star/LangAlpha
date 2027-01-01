"""Subprocesses on Windows' SelectorEventLoop.

The server chooses ``WindowsSelectorEventLoopPolicy`` because psycopg's async
mode needs it, and that loop cannot spawn a subprocess: ``create_subprocess_exec``
raises ``NotImplementedError``. ``async_process.spawn`` runs such children
through ``subprocess.Popen`` in a worker thread; these tests hold the drive
extractor and the headless-shell probe to that path.
"""

from __future__ import annotations

import asyncio
import os
import sys

import pytest

from src.server.services import async_process, headless_browser
from src.server.services.drive import extract

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="a SelectorEventLoop without subprocesses is Windows only"
)


def _run_on_selector(coro):
    loop = asyncio.SelectorEventLoop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def test_spawn_reads_a_child_on_the_selector_loop():
    async def scenario():
        assert async_process.needs_thread()
        proc = await async_process.spawn(
            sys.executable,
            "-c",
            "import sys; sys.stdout.write('echo:' + sys.stdin.buffer.read().decode())",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await proc.communicate(b"hi")
        assert out.strip() == b"echo:hi"
        assert proc.returncode == 0

    _run_on_selector(scenario())


def test_killed_child_is_reaped_and_returns_no_code_early():
    async def scenario():
        proc = await async_process.spawn(
            sys.executable,
            "-c",
            "import time; time.sleep(30)",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(proc.communicate(), 0.2)
        proc.kill()
        await asyncio.wait_for(proc.wait(), 5)
        assert proc.returncode is not None

    _run_on_selector(scenario())


def test_drive_extraction_runs_on_the_selector_loop(monkeypatch, tmp_path):
    script = tmp_path / "extract_child.py"
    script.write_text(
        "import sys\nsys.stdin.buffer.read()\nsys.stdout.buffer.write(b'ok 0\\nhello child')\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(extract, "_CHILD", str(script))

    result = _run_on_selector(extract._run_child("docx", b"payload"))
    assert result == ("ok", "hello child", False)


def test_headless_shell_probe_runs_on_the_selector_loop(monkeypatch, tmp_path):
    import playwright._impl._driver as driver

    folder = tmp_path / "pw"
    binary = folder / "chromium-123" / "chrome-headless-shell"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"")
    script = tmp_path / "fake_driver.py"
    # Node writes UTF-8 to a pipe, as the probe decodes; make the fake driver too.
    script.write_text(
        "import sys\nsys.stdout.reconfigure(encoding='utf-8')\n"
        "print('chromium-headless-shell revision 123')\n"
        f"print('Install location: ' + {str(folder)!r})\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(driver, "compute_driver_executable", lambda: (sys.executable, str(script)))
    monkeypatch.setattr(driver, "get_driver_env", lambda: os.environ.copy())

    found = _run_on_selector(headless_browser._headless_shell())
    assert found == str(binary)
