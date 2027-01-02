@echo off
rem Aodink autopilot scheduled wrapper. No console window when launched via
rem run-autopilot.vbs (wscript //B //Nologo).
rem Usage: run-autopilot.cmd [--market hk|us|cn|all] [--owner-id ID]
rem                          [--trigger NAME] [--force]
rem DB_* / FUTU_* / REDIS_* come from <repo>\.env; paths and owner come from
rem parameters or AODINK_REPO / AODINK_NATIVE_ROOT / AODINK_OWNER_ID.
setlocal EnableExtensions
chcp 65001 >nul
set "PYTHONUTF8=1"
set "SCRIPT_DIR=%~dp0"
for %%I in ("%SCRIPT_DIR%..\..\..") do set "DEFAULT_REPO=%%~fI"
if defined AODINK_REPO (set "REPO=%AODINK_REPO%") else (set "REPO=%DEFAULT_REPO%")
if defined AODINK_NATIVE_ROOT (set "HOME_DIR=%AODINK_NATIVE_ROOT%") else (set "HOME_DIR=D:\Aodink-native")
if defined AODINK_OWNER_ID (set "OWNER=%AODINK_OWNER_ID%") else (set "OWNER=local-dev-user")
set "MARKET=hk"
set "TRIGGER=scheduled"
set "FORCE="

:parse
if "%~1"=="" goto parsed
if /i "%~1"=="--market" (set "MARKET=%~2" & shift & shift & goto parse)
if /i "%~1"=="--owner-id" (set "OWNER=%~2" & shift & shift & goto parse)
if /i "%~1"=="--home" (set "HOME_DIR=%~2" & shift & shift & goto parse)
if /i "%~1"=="--repo" (set "REPO=%~2" & shift & shift & goto parse)
if /i "%~1"=="--trigger" (set "TRIGGER=%~2" & shift & shift & goto parse)
if /i "%~1"=="--force" (set "FORCE=--force" & shift & goto parse)
echo run-autopilot: unknown option %~1 1>&2
exit /b 2

:parsed
if exist "%REPO%\.env" for /f "usebackq tokens=1,* delims==" %%a in (`findstr /v /b "#" "%REPO%\.env"`) do set "%%a=%%b"
if not defined FUTU_HISTORY_DIR set "FUTU_HISTORY_DIR=%HOME_DIR%\futu_history"
if not exist "%HOME_DIR%\logs" mkdir "%HOME_DIR%\logs"
set "LOG=%HOME_DIR%\logs\autopilot.log"
set "FAIL_LOG=%HOME_DIR%\logs\autopilot-failures.log"
set "PY=%REPO%\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
set "LOG_MAX_BYTES=8388608"
call :rotate_log "%LOG%"
call :rotate_log "%FAIL_LOG%"
echo ==== %DATE% %TIME% market=%MARKET% trigger=%TRIGGER% owner=%OWNER% ====>>"%LOG%"

"%PY%" "%REPO%\scripts\ops\check_trading_day.py" --market %MARKET% --require-open %FORCE% >>"%LOG%" 2>&1
if errorlevel 2 goto precheck_failed
if errorlevel 1 goto closed

set "TRIGGER_ARG="
findstr /c:"--trigger" "%REPO%\scripts\ops\aodink_autopilot.py" >nul 2>&1
if not errorlevel 1 set "TRIGGER_ARG=--trigger %TRIGGER%"
set "AODINK_AUTOPILOT_TRIGGER=%TRIGGER%"
"%PY%" "%REPO%\scripts\ops\aodink_autopilot.py" --owner-id "%OWNER%" --once %TRIGGER_ARG% >>"%LOG%" 2>&1
set "RC=%ERRORLEVEL%"
echo ==== exit=%RC% ====>>"%LOG%"
if not "%RC%"=="0" goto record_failure
exit /b %RC%

:closed
echo ==== %DATE% %TIME% %MARKET% closed or outside session: skipping selection, running lightweight ledger sync ====>>"%LOG%"
call "%SCRIPT_DIR%run-ledger-sync.cmd" --owner-id "%OWNER%" --market %MARKET% --no-precheck >>"%LOG%" 2>&1
set "RC=%ERRORLEVEL%"
echo ==== exit=%RC% (closed market, ledger sync only) ====>>"%LOG%"
if not "%RC%"=="0" goto record_failure
exit /b 0

:precheck_failed
echo %DATE% %TIME% autopilot precheck error market=%MARKET% >>"%FAIL_LOG%"
echo ==== precheck failed ====>>"%LOG%"
exit /b 1

:record_failure
echo %DATE% %TIME% autopilot market=%MARKET% trigger=%TRIGGER% exit=%RC% >>"%FAIL_LOG%"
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
