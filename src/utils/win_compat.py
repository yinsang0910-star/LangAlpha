"""Windows shims for POSIX-only stdlib modules imported at module load.

``harness.core.sandbox`` is imported eagerly by the server, and several of its
modules (browser/livefs/toolset runtimes) ``import fcntl``, ``pwd``,
``termios`` or ``resource`` at the top even though they only run inside a
Linux sandbox. On Windows those names do not exist, so the whole backend would
fail to import. ``install()`` registers small stand-ins (only when the real
module is absent); ``fcntl.flock`` is backed by ``msvcrt.locking`` so
host-side file locks still hold across processes.

Linux-only. Installing on import means any importer gets the shims before its
own imports run; ``install()`` is idempotent. No-op on POSIX.
"""

from __future__ import annotations

import os
import sys
import types


def _install_fcntl() -> None:
    import time

    import msvcrt

    LOCK_SH, LOCK_EX, LOCK_NB, LOCK_UN = 1, 2, 4, 8
    mod = types.ModuleType("fcntl")
    mod.LOCK_SH, mod.LOCK_EX, mod.LOCK_NB, mod.LOCK_UN = LOCK_SH, LOCK_EX, LOCK_NB, LOCK_UN
    mod.FIONREAD = 0x541B

    def _one(held: object, mode: int) -> None:
        # flock() takes an open file or an fd; msvcrt.locking only an fd.
        fd = held.fileno() if hasattr(held, "fileno") else held
        pos = os.lseek(fd, 0, os.SEEK_CUR)
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, mode, 1)
        finally:
            os.lseek(fd, pos, os.SEEK_SET)

    def flock(fd: int, op: int) -> None:
        if op & LOCK_UN:
            _one(fd, msvcrt.LK_UNLCK)
            return
        if op & LOCK_NB:
            try:
                _one(fd, msvcrt.LK_NBLCK)
            except OSError as exc:
                raise BlockingIOError(exc.errno, "file is locked") from exc
            return
        # Blocking lock: msvcrt.LK_LOCK gives up after ~10s; retry like flock(2).
        while True:
            try:
                _one(fd, msvcrt.LK_NBLCK)
                return
            except OSError:
                time.sleep(0.05)

    def ioctl(fd: int, request: int, arg: object = 0, mutate_flag: bool = True) -> object:
        # Only called for FIONREAD on a POSIX pipe; report zero bytes pending.
        return arg

    mod.flock = flock
    mod.ioctl = ioctl
    sys.modules.setdefault("fcntl", mod)


def _install_pwd() -> None:
    class _Passwd:
        pw_name = pw_passwd = "user"
        pw_uid = pw_gid = 0
        pw_gecos = ""
        pw_shell = "cmd.exe"

        def __init__(self) -> None:
            self.pw_dir = os.path.expanduser("~")

    mod = types.ModuleType("pwd")

    def getpwuid(uid: int) -> _Passwd:
        # Only the machine's own uid (0 here) is known, as in the POSIX table.
        if uid != 0:
            raise KeyError(uid)
        return _Passwd()

    mod.getpwuid = getpwuid
    mod.getpwnam = lambda name: _Passwd()
    sys.modules.setdefault("pwd", mod)


def _install_termios() -> None:
    mod = types.ModuleType("termios")
    mod.FIONREAD = 0x541B
    mod.TIOCGWINSZ = 0x5413
    mod.TCSANOW = 0
    mod.tcgetattr = lambda fd: [0] * 7
    mod.tcsetattr = lambda fd, when, attrs: None
    sys.modules.setdefault("termios", mod)


def _install_resource() -> None:
    mod = types.ModuleType("resource")
    mod.RLIM_INFINITY = -1
    mod.RLIMIT_NOFILE = 4
    mod.RLIMIT_AS = 9
    mod.getrlimit = lambda which: (mod.RLIM_INFINITY, mod.RLIM_INFINITY)
    mod.setrlimit = lambda which, limits: None
    sys.modules.setdefault("resource", mod)


def install() -> None:
    """Register the Windows stand-ins; no-op elsewhere or once installed."""
    if sys.platform != "win32" or getattr(install, "done", False):
        return
    install.done = True  # type: ignore[attr-defined]
    _install_fcntl()
    _install_pwd()
    _install_termios()
    _install_resource()


# Installed on import so ``import src.utils.win_compat`` alone is enough.
install()
