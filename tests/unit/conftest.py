"""Socket tripwire: unit tests must not reach real network endpoints.

A mock that silently stops intercepting (e.g. after a module move breaks a
patch target) fails OPEN — the test goes green against live I/O. Blocking
socket creation turns that failure mode into a loud error. AF_UNIX stays
allowed: asyncio's event loop self-pipe is a unix socketpair.
"""

import contextlib
import socket
import sys
from pathlib import Path

import pytest
import pytest_socket

# uvloop binds ``socket.socket`` once, when it is imported. Imported first by
# a test with sockets blocked, it keeps the blocking class for the life of the
# worker and refuses a listener to every later test that is allowed one.
with contextlib.suppress(ImportError):  # Windows has no uvloop
    import uvloop  # noqa: F401

if sys.platform == "win32":
    # Windows' SelectorEventLoop builds its self-pipe from a loopback TCP
    # socketpair, which pytest_socket's guard refuses. Build only that pair
    # with the real socket class kept aside; the process-wide guard is never
    # lifted, so another thread cannot slip an unguarded socket through.
    _REAL_SOCKET = pytest_socket._true_socket

    def _loopback_socketpair(family=socket.AF_INET, type=socket.SOCK_STREAM, proto=0):
        if family not in (socket.AF_INET, socket.AF_INET6):
            raise ValueError("only a loopback socketpair is allowed in unit tests")
        if type != socket.SOCK_STREAM or proto != 0:
            raise ValueError("only a stream loopback socketpair is allowed in unit tests")
        host = "127.0.0.1" if family == socket.AF_INET else "::1"
        lsock = _REAL_SOCKET(family, type, proto)
        try:
            lsock.bind((host, 0))
            lsock.listen()
            addr, port = lsock.getsockname()[:2]
            csock = _REAL_SOCKET(family, type, proto)
            try:
                csock.setblocking(False)
                try:
                    csock.connect((addr, port))
                except (BlockingIOError, InterruptedError):
                    pass
                csock.setblocking(True)
                fd, _ = lsock._accept()
                ssock = _REAL_SOCKET(family, type, proto, fileno=fd)
            except BaseException:
                csock.close()
                raise
        finally:
            lsock.close()
        return ssock, csock

    socket.socketpair = _loopback_socketpair


@pytest.fixture(autouse=True)
def _no_real_sockets(request):
    if request.node.get_closest_marker("enable_socket"):
        yield
        return
    pytest_socket.disable_socket(allow_unix_socket=True)
    yield
    pytest_socket.enable_socket()


@pytest.fixture(autouse=True)
def _reader_pool_follows_cache_client(monkeypatch):
    """Alias the dedicated stream-reader pool onto the injected cache client.

    Blocking XREADs moved off the cache pool in production, but unit tests
    inject their fakes through ``get_cache_client``. Without this the readers
    would build a real ``BlockingConnectionPool`` and block inside XREAD; the
    accessor deliberately has no cache fallback of its own.

    One seam, and it follows whichever client the caller resolved, because the
    accessor is handed that client rather than looking one up. A test wanting
    real reader-pool behavior overrides this single symbol.
    """
    from src.utils.cache import stream_pool

    async def _reader(cache):
        return getattr(cache, "client", None)

    monkeypatch.setattr(stream_pool, "get_stream_reader_client", _reader)


@pytest.fixture(autouse=True)
def _empty_user_skill_bundle(monkeypatch):
    """Stub the per-turn user-skill bundle to empty for unit tests.

    ``resolve_llm_config`` loads it from Postgres on every turn; unit tests
    have no pool. Both binding sites are patched: the package attribute the
    lazy imports resolve, and the defining module's global that
    ``sandbox_skill_sync_params`` calls. Tests *about* the bundle itself put
    the real function back — see ``server/services/user_skills/conftest.py``.
    """
    from src.server.services import user_skills
    from src.server.services.user_skills import materialize

    async def _empty(user_id, workspace_id=None):
        return user_skills.EMPTY_USER_SKILL_BUNDLE

    monkeypatch.setattr(user_skills, "load_user_skill_bundle", _empty)
    monkeypatch.setattr(materialize, "load_user_skill_bundle", _empty)


@pytest.fixture(autouse=True)
def _no_user_subagents(monkeypatch):
    """Stub each user's subagent rows, and their plugins' subagents, to none
    for unit tests.

    ``resolve_llm_config`` reads them from Postgres on every agent turn, and
    unit tests have no pool. A user with no rows is also the case whose turn
    must match a build that never read any.
    """
    from src.server.database import plugin_subagents, user_subagents

    async def _none(user_id, *, conn=None):
        return []

    @contextlib.asynccontextmanager
    async def _no_snapshot():
        yield None

    monkeypatch.setattr(user_subagents, "list_user_subagents", _none)
    monkeypatch.setattr(plugin_subagents, "list_user_plugin_subagents", _none)
    monkeypatch.setattr(plugin_subagents, "subagents_snapshot", _no_snapshot)


@pytest.fixture(autouse=True)
def _no_host_claude_code_managed(monkeypatch, tmp_path_factory):
    """Point Claude Code's managed-settings paths at folders that do not exist.

    The check runs the real script, so on a machine with an organization's
    managed settings installed (``/etc/claude-code``) every computer the
    tests stand up, the backend's own included, would read as policy-blocked.
    Tests *about* the check set these paths themselves.
    """
    from harness.core import claude_code_managed

    empty = tmp_path_factory.getbasetemp() / "no-claude-code-managed"
    for name in ("CLAUDE_CODE_MANAGED_DIR_LINUX", "CLAUDE_CODE_MANAGED_DIR_MAC", "MAC_MANAGED_PREFERENCES_DIR"):
        monkeypatch.setattr(claude_code_managed, name, str(empty / name))
    # Windows reads the host's ProgramData\ClaudeCode; point it at nothing too.
    monkeypatch.setenv("ProgramData", str(empty / "ProgramData"))


@pytest.fixture(autouse=True)
def _no_db_observability_connection(monkeypatch):
    """Keep OTel metric callbacks from dialling the host's Postgres.

    ``src.observability.db_callbacks`` opens a real sync connection when its
    gauges are collected; a unit test has no database and must never reach
    the production one.
    """
    from src.observability import db_callbacks

    def _refuse():
        raise RuntimeError("unit tests must not open the observability DB connection")

    monkeypatch.setattr(db_callbacks, "_connect", _refuse)
    db_callbacks._reset_conn()


@pytest.fixture(autouse=True)
def _no_claude_plan_rows(monkeypatch):
    """Stub the Claude plan's rows (``claude_code_plan``) to none for unit tests.

    Settings, admission, every token save and removal, and a Claude Code
    run's reports read or write them, and unit tests have no pool. A test
    about the plan state installs its own store over this one.
    """
    from src.server.database import claude_code_plan

    async def _none(*_args, **_kwargs):
        return None

    async def _kept(*_args, **_kwargs):
        return True

    async def _no_rows(user_id, credentials=None):
        return {}

    monkeypatch.setattr(claude_code_plan, "forget_plan", _none)
    monkeypatch.setattr(claude_code_plan, "drop_plan", _none)
    monkeypatch.setattr(claude_code_plan, "update_plan", _kept)
    monkeypatch.setattr(claude_code_plan, "get_plans", _no_rows)


@pytest.fixture(scope="session")
def shipped_skill_md():
    """Locate a shipped skill's SKILL.md on disk, by name.

    A registry entry's ``skill_md_path`` is where the *agent* reaches the file
    inside a sandbox, not where this repo keeps it: the shipped skills live in
    the bundle that declares them, and the sync flattens every source into one
    directory. Joining that suffix onto the repo root reads as correct and is
    not, so the lookup asks the bundles instead.
    """
    from harness.config.plugins import bundled_skill_dirs

    def find(name: str) -> Path:
        for root in bundled_skill_dirs():
            candidate = root / name / "SKILL.md"
            if candidate.is_file():
                return candidate
        raise AssertionError(f"no bundle ships a {name!r} skill")

    return find
