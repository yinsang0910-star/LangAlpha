"""Async subprocess spawning on event loops that cannot do it themselves.

The server pins ``WindowsSelectorEventLoopPolicy`` on Windows because psycopg's
async connections need it, and a SelectorEventLoop there cannot spawn a
subprocess: ``asyncio.create_subprocess_exec`` raises ``NotImplementedError``.
``spawn`` falls back to ``subprocess.Popen`` driven from a worker thread on
that loop; every other loop gets the ordinary asyncio child.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from typing import Any

_PIPE = asyncio.subprocess.PIPE
_DEVNULL = asyncio.subprocess.DEVNULL
_NONE = asyncio.subprocess.STDOUT
_TO_POPEN = {_PIPE: subprocess.PIPE, _DEVNULL: subprocess.DEVNULL, _NONE: subprocess.STDOUT}


class _ThreadedProcess:
    """The slice of ``asyncio.subprocess.Process`` the callers use, over Popen."""

    def __init__(self, args: tuple[str, ...], *, env=None, stdin=None, stdout=None, stderr=None) -> None:
        self._proc = subprocess.Popen(
            args,
            stdin=_TO_POPEN.get(stdin, stdin),
            stdout=_TO_POPEN.get(stdout, stdout),
            stderr=_TO_POPEN.get(stderr, stderr),
            env=env,
        )

    @property
    def returncode(self) -> int | None:
        return self._proc.returncode

    def kill(self) -> None:
        if self._proc.returncode is None:
            self._proc.kill()

    async def communicate(self, data: bytes | None = None) -> tuple[bytes, bytes]:
        return await asyncio.to_thread(self._proc.communicate, data)

    async def wait(self) -> int:
        return await asyncio.to_thread(self._proc.wait)


def needs_thread(loop: asyncio.AbstractEventLoop | None = None) -> bool:
    """Whether this loop is Windows' SelectorEventLoop, which has no subprocesses."""
    loop = loop or asyncio.get_running_loop()
    return sys.platform == "win32" and isinstance(loop, asyncio.SelectorEventLoop)


async def spawn(*args: Any, **kwargs: Any) -> Any:
    """Start a child for ``communicate``/``kill``/``wait``, on any event loop."""
    if needs_thread():
        command = tuple(str(a) for a in args)
        return _ThreadedProcess(command, **kwargs)
    return await asyncio.create_subprocess_exec(*args, **kwargs)
