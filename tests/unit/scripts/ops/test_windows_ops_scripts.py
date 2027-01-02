"""The Windows ops scripts: hidden launch, no secrets, calendar precheck."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
WINDOWS = ROOT / "scripts" / "ops" / "windows"
CHECK = ROOT / "scripts" / "ops" / "check_trading_day.py"

SCRIPTS = (
    "start-aodink.ps1",
    "stop-aodink.ps1",
    "start-services.vbs",
    "run-autopilot.cmd",
    "run-autopilot.vbs",
    "run-ledger-sync.cmd",
    "run-ledger-sync.vbs",
    "run-prune-runs.cmd",
    "run-prune-runs.vbs",
    "install-aodink-tasks.ps1",
    "README.md",
)


def _read(name: str) -> str:
    return (WINDOWS / name).read_text(encoding="utf-8")


def test_every_script_and_readme_is_tracked():
    for name in SCRIPTS:
        assert (WINDOWS / name).is_file(), name
    assert CHECK.is_file()


def test_no_secret_or_removed_route_lives_in_the_scripts():
    combined = "\n".join(_read(name) for name in SCRIPTS if not name.endswith(".md"))
    assert "PYTHONUTF8=1" in combined  # runtime encoding, not a test-environment hack
    for name in SCRIPTS:
        if name.endswith(".md"):
            continue
        text = _read(name)
        assert "/aodink" not in text, name
    # No literal password assignment or redis-cli -a with a fixed secret.
    assert not re.search(r"PASSWORD\s*=\s*['\"][^$'\"]+['\"]", combined)
    assert not re.search(r"-a\s+redis\b", combined)
    # Machine paths and owner are parameters / .env, never secrets.
    assert "Read-DotEnv" in _read("start-aodink.ps1")
    assert "Read-DotEnv" in _read("stop-aodink.ps1")


def test_start_is_hidden_and_checks_real_entry_points():
    text = _read("start-aodink.ps1")
    assert "Win32_ProcessStartup" in text and "ShowWindow = [uint16]0" in text
    assert r'-X utf8 `"$Repo\server.py`"' in text
    assert "/api/v1/autopilot/config" in text
    assert "http://127.0.0.1:$FrontendPort/" in text
    assert "Test-Listening" in text and "Wait-Port" in text


def test_stop_is_reverse_order_and_guards_pid_files():
    text = _read("stop-aodink.ps1")
    order = [
        text.index("Stop-Port $FrontendPort"),
        text.index("Stop-Port $BackendPort"),
        text.index("Test-Listening $RedisPort"),
        text.index("Test-Listening $PgPort"),
    ]
    assert order == sorted(order)
    assert "Read-PidFile" in text and "Get-ProcessParents" in text
    assert "Remove-Item $PidFile" in text
    # A port listener is killed only when its process name and command line
    # identify it as Aodink's.
    assert "Test-AodinkProcess" in text and "CommandLine" in text and "$proc.Name" in text
    assert "Win32_Process" in text and "refusing to stop" in text
    assert "Test-PathMention" in text and "ExecutablePath" in text
    assert "Test-AodinkProcess $procId 'redis'" in text
    assert "VerifyPid" in text


def test_autopilot_wrapper_prechecks_calendar_and_logs_failures():
    text = _read("run-autopilot.cmd")
    assert "check_trading_day.py" in text
    assert "--require-open" in text
    assert "autopilot-failures.log" in text
    assert "--trigger" in text and "run-ledger-sync.cmd" in text
    assert "--force" in text
    vbs = _read("run-autopilot.vbs")
    assert "wscript.exe //B //Nologo" in vbs
    assert "shell.Run(cmd, 0, True)" in vbs and "WScript.Quit rc" in vbs


def test_ledger_sync_wrapper_runs_reconciliation_even_when_closed():
    text = _read("run-ledger-sync.cmd")
    assert "check_trading_day.py" in text
    assert "ledger reconciliation still runs" in text
    assert "autopilot-failures.log" in text
    vbs = _read("run-ledger-sync.vbs")
    assert "wscript.exe //B //Nologo" in vbs
    assert "shell.Run(cmd, 0, True)" in vbs and "WScript.Quit rc" in vbs
    assert "WScript.Quit shell.Run(cmd, 0, True)" in _read("start-services.vbs")


def test_install_registers_both_sessions_and_ledger_sync_hidden():
    text = _read("install-aodink-tasks.ps1")
    for name in (
        "Aodink-Services",
        "Aodink-Autopilot-HK",
        "Aodink-Autopilot-US",
        "Aodink-Ledger-Sync",
        "Aodink-Prune-Runs",
    ):
        assert name in text
    assert "09:25" in text and "21:25" in text and "17:10" in text
    assert "-DaysOfWeek Sunday" in text and "04:10" in text
    assert "run-prune-runs.vbs" in text
    assert "New-TimeSpan -Hours 7 -Minutes 40" in text
    assert "//B" in text and "//Nologo" in text and "wscript.exe" in text
    assert "-DryRun" in text


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows Script Host")
@pytest.mark.parametrize("launcher", ["run-autopilot", "run-ledger-sync", "run-prune-runs"])
def test_vbs_forwards_arguments(tmp_path, launcher):
    folder = tmp_path / "scheduled task"
    folder.mkdir()
    script = folder / f"{launcher}.vbs"
    shutil.copyfile(WINDOWS / script.name, script)
    script.with_suffix(".cmd").write_text(
        '@echo %* >"%~dp0args.txt"\n@exit /b 0\n', encoding="ascii"
    )
    args = ["--market", "hk", "--owner-id", "test owner", "--home", "home dir"]
    subprocess.run(["cscript.exe", "//B", "//Nologo", str(script), *args], check=True)
    assert (folder / "args.txt").read_text(encoding="ascii").strip() == " ".join(
        f'"{arg}"' for arg in args
    )


@pytest.mark.skipif(sys.platform != "win32", reason="a Windows checkout keeps .cmd/.vbs CRLF")
def test_cmd_and_vbs_files_use_crlf_line_endings():
    for name in (
        "run-autopilot.cmd",
        "run-autopilot.vbs",
        "run-ledger-sync.cmd",
        "run-ledger-sync.vbs",
        "run-prune-runs.cmd",
        "run-prune-runs.vbs",
        "start-services.vbs",
    ):
        raw = (WINDOWS / name).read_bytes()
        assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b""), name


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell and process command lines are Windows-only")
def test_stop_ownership_filter_requires_this_repo_and_matching_role(tmp_path):
    powershell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    assert powershell, "PowerShell is required on Windows"
    script = WINDOWS / "stop-aodink.ps1"

    def verify(pid, role, repo=ROOT):
        done = subprocess.run(
            [
                powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                "-Repo", str(repo), "-Root", str(tmp_path / "native"),
                "-VerifyPid", str(pid), "-VerifyRole", role,
            ],
            capture_output=True, text=True, timeout=60,
        )
        return done.returncode, done.stdout.strip(), done.stderr.strip()

    # The interpreter itself may live in the checkout under .venv/Scripts.
    exe = Path(sys.executable)
    repo = exe.parents[2] if exe.parent.name.lower() == "scripts" else exe.parent
    wait = "import sys; sys.stdin.read()"
    with subprocess.Popen([exe, "-c", wait, r"C:\OtherProject\server.py"], stdin=subprocess.PIPE) as foreign:
        assert verify(foreign.pid, "backend", repo)[:2] == (1, "NOT_AODINK_PROCESS")

    with subprocess.Popen([exe, "-c", wait, ROOT / "server.py"], stdin=subprocess.PIPE) as owned:
        assert verify(owned.pid, "backend")[:2] == (0, "AODINK_PROCESS")
        assert verify(owned.pid, "web")[:2] == (1, "NOT_AODINK_PROCESS")

    # Only the parent names the checkout, as with the old cmd /c launcher.
    launcher = (
        "import subprocess, sys; "
        "subprocess.run([sys.executable, '-c', sys.argv[1], 'server.py'])"
    )
    child = "import os; print(os.getpid(), flush=True); " + wait
    with subprocess.Popen(
        [sys._base_executable, "-c", launcher, child, ROOT], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    ) as parent:
        assert verify(int(parent.stdout.readline()), "backend")[:2] == (0, "AODINK_PROCESS")


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell parser is available on Windows")
def test_powershell_scripts_parse_without_syntax_errors():
    powershell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    assert powershell, "PowerShell is required on Windows"
    for name in ("start-aodink.ps1", "stop-aodink.ps1", "install-aodink-tasks.ps1"):
        path = str(WINDOWS / name).replace("'", "''")
        command = (
            "$t=$null; $e=$null; "
            f"[void][System.Management.Automation.Language.Parser]::ParseFile('{path}', [ref]$t, [ref]$e); "
            "if ($e.Count -gt 0) { $e | ForEach-Object { $_.Message }; exit 1 } else { exit 0 }"
        )
        done = subprocess.run(
            [powershell, "-NoProfile", "-Command", command],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert done.returncode == 0, f"{name}: {done.stdout} {done.stderr}"


@pytest.mark.skipif(sys.platform != "win32", reason="cmd.exe runs the wrapper syntax check")
def test_windows_wrappers_accept_help_free_unknown_option_error():
    done = subprocess.run(
        ["cmd.exe", "/c", str(WINDOWS / "run-autopilot.cmd"), "--definitely-unknown"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 2
    assert "unknown option" in done.stdout + done.stderr

def test_logs_rotate_instead_of_growing_without_bound():
    for name in ("run-autopilot.cmd", "run-ledger-sync.cmd", "run-prune-runs.cmd"):
        text = _read(name)
        assert "LOG_MAX_BYTES=8388608" in text, name
        assert 'call :rotate_log "%LOG%"' in text, name
        assert "move /Y" in text and ".1" in text, name
    start = _read("start-aodink.ps1")
    assert "function Rotate-Log" in start and "$MaxBytes = 8388608" in start
    for log in (
        "backend.log",
        "backend.err.log",
        "frontend.log",
        "frontend.err.log",
        "postgres.log",
        "redis-stdout.log",
        "futu-adapter.log",
        "futu-adapter.err.log",
    ):
        assert f"Rotate-Log (Join-Path $Logs '{log}')" in start, log
    assert "Rotate-Log $ProgressLog" in start


def test_prune_wrapper_and_weekly_hidden_task():
    cmd = _read("run-prune-runs.cmd")
    assert "prune_old_runs.py" in cmd
    assert "--owner-id" in cmd and "--days" in cmd and "--dry-run" in cmd
    assert "autopilot-failures.log" in cmd
    vbs = _read("run-prune-runs.vbs")
    assert "wscript.exe //B //Nologo" in vbs or "run-prune-runs.vbs" in vbs
    assert "shell.Run(cmd, 0, True)" in vbs and "WScript.Quit rc" in vbs
    install = _read("install-aodink-tasks.ps1")
    assert "Aodink-Prune-Runs" in install and "run-prune-runs.vbs" in install
    readme = _read("README.md")
    assert "prune_old_runs.py" in readme and "Aodink-Prune-Runs" in readme
    assert "retention" in readme


def test_futu_adapter_is_optional_and_never_gets_its_token_on_the_command_line():
    start = _read("start-aodink.ps1")
    assert "FUTU_OPEND_ADAPTER_TOKEN" in start
    assert "futu_opend_adapter" in start and "futu-adapter.log" in start
    adapter_line = next(
        line for line in start.splitlines() if "-m src.server.futu_opend_adapter" in line
    )
    assert "TOKEN" not in adapter_line and "$adapterToken" not in adapter_line
    stop = _read("stop-aodink.ps1")
    assert "FUTU_OPEND_ADAPTER_TOKEN" in stop and "'futu'" in stop
    assert "futu_opend_adapter" in stop


@pytest.mark.skipif(sys.platform != "win32", reason="PowerShell and process command lines are Windows-only")
def test_stop_ownership_filter_recognises_the_futu_adapter_only_in_this_repo(tmp_path):
    powershell = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    assert powershell, "PowerShell is required on Windows"
    script = WINDOWS / "stop-aodink.ps1"
    exe = Path(sys.executable)
    repo = exe.parents[2] if exe.parent.name.lower() == "scripts" else exe.parent
    wait = "import sys; sys.stdin.read()"

    def verify(pid, role, repo=repo):
        done = subprocess.run(
            [
                powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                "-Repo", str(repo), "-Root", str(tmp_path / "native"),
                "-VerifyPid", str(pid), "-VerifyRole", role,
            ],
            capture_output=True, text=True, timeout=60,
        )
        return done.returncode, done.stdout.strip()

    def child_pids(pid):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            done = subprocess.run(
                [
                    powershell, "-NoProfile", "-Command",
                    f"(Get-CimInstance Win32_Process -Filter 'ParentProcessId={pid}').ProcessId",
                ],
                capture_output=True, text=True, timeout=30,
            )
            found = [int(x) for x in done.stdout.split() if x.isdigit()]
            if found:
                return found
            time.sleep(0.1)
        return []

    # A minimal blocking stub module under tmp_path, loaded by cwd so it binds
    # no port and touches no OpenD; cwd puts it ahead of any PYTHONPATH copy.
    stub = tmp_path / "stub"
    (stub / "src" / "server").mkdir(parents=True)
    (stub / "src" / "__init__.py").write_text("", encoding="utf-8")
    (stub / "src" / "server" / "__init__.py").write_text("", encoding="utf-8")
    module = stub / "src" / "server" / "futu_opend_adapter.py"

    def launch(argv, *, env=None):
        return subprocess.Popen(
            argv, cwd=str(stub), stdin=subprocess.PIPE, env=env
        )

    # Positive: the real launch shape, without -c: this repo's venv python,
    # -X utf8, and -m src.server.futu_opend_adapter.
    module.write_text(wait + "\n", encoding="utf-8")
    with launch([str(exe), "-X", "utf8", "-m", "src.server.futu_opend_adapter"]) as owned:
        assert verify(owned.pid, "futu", repo) == (0, "AODINK_PROCESS")
        assert verify(owned.pid, "backend", repo) == (1, "NOT_AODINK_PROCESS")
        # Windows' venv launcher starts a base interpreter that owns the
        # socket; it is accepted only through its venv parent's own launch.
        for child in child_pids(owned.pid):
            assert verify(child, "futu", repo) == (0, "AODINK_PROCESS")

    pythonw = exe.with_name("pythonw.exe")
    if pythonw.exists():
        with launch([str(pythonw), "-X", "utf8", "-m", "src.server.futu_opend_adapter"]) as ownedw:
            assert verify(ownedw.pid, "futu", repo) == (0, "AODINK_PROCESS")
            for child in child_pids(ownedw.pid):
                assert verify(child, "futu", repo) == (0, "AODINK_PROCESS")

    # -c is never accepted, even with the module text after it.
    with launch([str(exe), "-c", wait, "-X", "utf8", "-m", "src.server.futu_opend_adapter"]) as sneaky:
        assert verify(sneaky.pid, "futu", repo) == (1, "NOT_AODINK_PROCESS")
        for child in child_pids(sneaky.pid):
            assert verify(child, "futu", repo) == (1, "NOT_AODINK_PROCESS")

    # Parent-chain negative: the stub adapter starts a child that itself runs
    # only -c wait; not running the module is refused whoever its parent is.
    spawn_code = (
        "import os, subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.read()'], stdin=subprocess.PIPE)\n"
        "open(os.environ['STUB_CHILD_PID_FILE'], 'w').write(str(child.pid))\n"
        "try:\n"
        "    sys.stdin.read()\n"
        "finally:\n"
        "    child.stdin.close()\n"
    )
    module.write_text(spawn_code, encoding="utf-8")
    pid_file = tmp_path / "futu-child.pid"
    with launch(
        [str(exe), "-X", "utf8", "-m", "src.server.futu_opend_adapter"],
        env={**os.environ, "STUB_CHILD_PID_FILE": str(pid_file)},
    ) as parent:
        deadline = time.monotonic() + 5
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert pid_file.exists(), "stub adapter did not report its child"
        child_pid = int(pid_file.read_text(encoding="utf-8").strip())
        assert verify(child_pid, "futu", repo) == (1, "NOT_AODINK_PROCESS")
        assert verify(parent.pid, "futu", repo) == (0, "AODINK_PROCESS")

    # Another project's Python naming the repo and the module is never ours.
    base = Path(getattr(sys, "_base_executable", sys.executable))
    with launch(
        [str(base), "-c", wait, "--repo", str(repo), "-m", "src.server.futu_opend_adapter"]
    ) as foreign:
        assert verify(foreign.pid, "futu", repo) == (1, "NOT_AODINK_PROCESS")
    with launch(
        [str(base), "-c", wait, f"{repo}\\tool.py", "-m", "src.server.futu_opend_adapter"]
    ) as foreign_script:
        assert verify(foreign_script.pid, "futu", repo) == (1, "NOT_AODINK_PROCESS")
    with launch([str(base), "-X", "utf8", "-m", "src.server.futu_opend_adapter"]) as foreign_module:
        assert verify(foreign_module.pid, "futu", repo) == (1, "NOT_AODINK_PROCESS")
