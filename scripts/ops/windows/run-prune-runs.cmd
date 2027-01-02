@echo off
rem Aodink run-prune-runs scheduled wrapper. No console window when launched via
rem run-prune-runs.vbs (wscript //B //Nologo).
rem Usage: run-prune-runs.cmd [--owner-id ID] [--days N] [--dry-run] [--home DIR] [--repo DIR]
rem Retention comes from --days or the owner's active ops:retention asset; with
rem neither the script only reports. DB_* come from <repo>\.env.
setlocal EnableExtensions
chcp 65001 >nul
set "PYTHONUTF8=1"
set "SCRIPT_DIR=%~dp0"
for %%I in ("%SCRIPT_DIR%..\..\..") do set "DEFAULT_REPO=%%~fI"
if defined AODINK_REPO (set "REPO=%AODINK_REPO%") else (set "REPO=%DEFAULT_REPO%")
if defined AODINK_NATIVE_ROOT (set "HOME_DIR=%AODINK_NATIVE_ROOT%") else (set "HOME_DIR=D:\Aodink-native")
if defined AODINK_OWNER_ID (set "OWNER=%AODINK_OWNER_ID%") else (set "OWNER=local-dev-user")
set "EXTRA="

:parse
if "%~1"=="" goto parsed
if /i "%~1"=="--owner-id" (set "OWNER=%~2" & shift & shift & goto parse)
if /i "%~1"=="--home" (set "HOME_DIR=%~2" & shift & shift & goto parse)
if /i "%~1"=="--repo" (set "REPO=%~2" & shift & shift & goto parse)
if /i "%~1"=="--days" (set "EXTRA=%EXTRA% --days %~2" & shift & shift & goto parse)
if /i "%~1"=="--dry-run" (set "EXTRA=%EXTRA% --dry-run" & shift & goto parse)
echo run-prune-runs: unknown option %~1 1>&2
exit /b 2

:parsed
if exist "%REPO%\.env" for /f "usebackq tokens=1,* delims==" %%a in (`findstr /v /b "#" "%REPO%\.env"`) do set "%%a=%%b"
if not exist "%HOME_DIR%\logs" mkdir "%HOME_DIR%\logs"
set "LOG=%HOME_DIR%\logs\prune-runs.log"
set "FAIL_LOG=%HOME_DIR%\logs\autopilot-failures.log"
set "PY=%REPO%\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
set "LOG_MAX_BYTES=8388608"
call :rotate_log "%LOG%"
call :rotate_log "%FAIL_LOG%"
echo ==== %DATE% %TIME% owner=%OWNER% ====>>"%LOG%"

"%PY%" "%REPO%\scripts\ops\prune_old_runs.py" --owner-id "%OWNER%" %EXTRA% >>"%LOG%" 2>&1
set "RC=%ERRORLEVEL%"
echo ==== exit=%RC% ====>>"%LOG%"
if not "%RC%"=="0" goto record_failure
exit /b %RC%

:record_failure
echo %DATE% %TIME% prune-runs owner=%OWNER% exit=%RC% >>"%FAIL_LOG%"
exit /b %RC%

:rotate_log
rem Rotate one log past LOG_MAX_BYTES to <name>.1 so it never grows without bound.
if not exist "%~1" exit /b 0
set "LOG_BYTES="
for %%F in ("%~1") do set "LOG_BYTES=%%~zF"
if not defined LOG_BYTES exit /b 0
if %LOG_BYTES% LEQ %LOG_MAX_BYTES% exit /b 0
move /Y "%~1" "%~1.1" >nul
exit /b 0
