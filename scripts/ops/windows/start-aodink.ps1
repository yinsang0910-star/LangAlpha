# Aodink Windows native launcher / Aodink Windows 原生启动脚本
# Usage / 用法:
#   powershell -ExecutionPolicy Bypass -File scripts\ops\windows\start-aodink.ps1 [-Repo <path>] [-Root <path>]
# Order / 顺序: PostgreSQL (5433) -> Redis (6379) -> backend (8000) -> frontend (5173).
# Idempotent / 幂等: an already listening port is skipped. Logs live under <Root>\logs.
# No secrets live in this file: DB_* / REDIS_PASSWORD come from <Repo>\.env, and
# paths / owner / ports are parameters or AODINK_NATIVE_ROOT.
#
# Every background process is started through WMI Win32_Process.Create with
# Win32_ProcessStartup.ShowWindow = 0 (SW_HIDE): it inherits no stdout/stderr
# pipe from the caller, so a terminal or pipe never hangs on a long-lived child,
# and no black console window appears in the taskbar/Alt-Tab.
param(
    [string]$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path,
    [string]$Root = $(if ($env:AODINK_NATIVE_ROOT) { $env:AODINK_NATIVE_ROOT } else { 'D:\Aodink-native' }),
    [int]$PgPort = 5433,
    [int]$RedisPort = 6379,
    [int]$BackendPort = 8000,
    [int]$FrontendPort = 5173,
    [string]$DbName = 'aodink',
    [string]$DbUser = 'postgres'
)
$ErrorActionPreference = 'Stop'
$Logs = Join-Path $Root 'logs'
New-Item -ItemType Directory -Force $Logs | Out-Null
$ProgressLog = Join-Path $Logs 'start-progress.log'

function Read-DotEnv([string]$Path) {
    $map = @{}
    if (Test-Path $Path) {
        foreach ($line in Get-Content -Path $Path -Encoding UTF8) {
            $text = $line.Trim()
            if (-not $text -or $text.StartsWith('#')) { continue }
            $at = $text.IndexOf('=')
            if ($at -le 0) { continue }
            $map[$text.Substring(0, $at).Trim()] = $text.Substring($at + 1).Trim()
        }
    }
    return $map
}

$DotEnv = Read-DotEnv (Join-Path $Repo '.env')

function Rotate-Log([string]$Path, [long]$MaxBytes = 8388608) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    $size = (Get-Item -LiteralPath $Path).Length
    if ($size -le $MaxBytes) { return }
    Move-Item -LiteralPath $Path -Destination "$Path.1" -Force
    Write-Host "[logs] rotated $(Split-Path -Leaf $Path) ($size bytes) -> .1"
}

function Log([string]$Message) {
    $line = "{0} {1}" -f (Get-Date -Format 'HH:mm:ss'), $Message
    Add-Content -Path $ProgressLog -Value $line -Encoding UTF8
    Write-Host $Message
}

function Test-Listening([int]$Port) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
        if ($iar.AsyncWaitHandle.WaitOne(300)) { $client.EndConnect($iar); return $true }
        return $false
    } catch { return $false } finally { $client.Close() }
}

function Wait-Port([int]$Port, [int]$TimeoutSec) {
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        if (Test-Listening $Port) { return $true }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Get-HttpStatus([string]$Url) {
    try {
        $r = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 5
        return [int]$r.StatusCode
    } catch {
        $resp = $_.Exception.Response
        if ($resp) { try { return [int]$resp.StatusCode } catch { } }
        return 0
    }
}

function Wait-Http([string]$Url, [int]$TimeoutSec, [int[]]$AcceptStatus) {
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        $code = Get-HttpStatus $Url
        if ($AcceptStatus -contains $code) { return $true }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

function Start-Detached([string]$CommandLine, [string]$WorkDir, [string]$Label) {
    $startup = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ ShowWindow = [uint16]0 }
    $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine = $CommandLine; CurrentDirectory = $WorkDir; ProcessStartupInformation = $startup
    }
    if ($r.ReturnValue -ne 0) {
        throw "$Label launch failed (Win32_Process.Create rc=$($r.ReturnValue)); see $Logs"
    }
    return [int]$r.ProcessId
}

Rotate-Log $ProgressLog
try {
    if (-not (Test-Path $Repo)) { throw "Repo path not found: $Repo" }
    if ($DotEnv.ContainsKey('DB_PASSWORD')) { $env:PGPASSWORD = $DotEnv['DB_PASSWORD'] }

    # 1) PostgreSQL 16.9 portable, 127.0.0.1:5433
    if (Test-Listening $PgPort) {
        Log "[pg] already running on 127.0.0.1:$PgPort"
    } else {
        Rotate-Log (Join-Path $Logs 'postgres.log')
        Rotate-Log (Join-Path $Logs 'pg-ctl-start.log')
        $pgCmd = "cmd.exe /c $Root\pgsql\bin\pg_ctl.exe -D $Root\pgdata -l $Logs\postgres.log start >> $Logs\pg-ctl-start.log 2>&1"
        Start-Detached $pgCmd $Root 'pg' | Out-Null
        if (-not (Wait-Port $PgPort 30)) { throw "PostgreSQL failed to start; see $Logs\postgres.log and $Logs\pg-ctl-start.log" }
        Log "[pg] started on 127.0.0.1:$PgPort"
    }
    $safeDb = $DbName -replace "'", "''"
    $hasDb = & "$Root\pgsql\bin\psql.exe" -h 127.0.0.1 -p $PgPort -U $DbUser -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='$safeDb'" 2>$null
    if ("$hasDb".Trim() -ne '1') {
        & "$Root\pgsql\bin\createdb.exe" -h 127.0.0.1 -p $PgPort -U $DbUser $DbName
        if ($LASTEXITCODE -ne 0) { throw "createdb $DbName failed; see $Logs\postgres.log" }
        Log "[pg] created database $DbName"
    }

    # 2) Redis, 127.0.0.1:6379. Password comes from REDIS_PASSWORD in .env, never here.
    if (Test-Listening $RedisPort) {
        Log "[redis] already running on 127.0.0.1:$RedisPort"
    } else {
        Rotate-Log (Join-Path $Logs 'redis-stdout.log')
        $redisCmd = "cmd.exe /c $Root\redis\redis-server.exe $Root\redis\redis.conf >> $Logs\redis-stdout.log 2>&1"
        Start-Detached $redisCmd "$Root\redis" 'redis' | Out-Null
        if (-not (Wait-Port $RedisPort 15)) { throw "Redis failed to start; see $Logs\redis-stdout.log" }
        Log "[redis] started on 127.0.0.1:$RedisPort"
    }
    $redisCli = Join-Path $Root 'redis\redis-cli.exe'
    $pingArgs = @('-h', '127.0.0.1', '-p', "$RedisPort")
    if ($DotEnv.ContainsKey('REDIS_PASSWORD') -and $DotEnv['REDIS_PASSWORD']) {
        $pingArgs += @('-a', $DotEnv['REDIS_PASSWORD'], '--no-auth-warning')
    }
    $pingArgs += 'ping'
    $pong = ''
    $deadline = (Get-Date).AddSeconds(15)
    while ((Get-Date) -lt $deadline) {
        $pong = (& $redisCli @pingArgs 2>$null | Out-String).Trim()
        if ($pong -eq 'PONG') { break }
        Start-Sleep -Milliseconds 500
    }
    if ($pong -ne 'PONG') { throw "Redis did not answer PING; see $Logs\redis-stdout.log" }

    # 3) Backend (FastAPI/uvicorn), 127.0.0.1:8000. The app reads .env from cwd.
    if (Test-Listening $BackendPort) {
        Log "[backend] already running on 127.0.0.1:$BackendPort"
    } else {
        $futuDir = if ($DotEnv.ContainsKey('FUTU_HISTORY_DIR') -and $DotEnv['FUTU_HISTORY_DIR']) { $DotEnv['FUTU_HISTORY_DIR'] } else { Join-Path $Root 'futu_history' }
        Rotate-Log (Join-Path $Logs 'backend.log')
        Rotate-Log (Join-Path $Logs 'backend.err.log')
        $cmd = "cmd.exe /c set PYTHONUTF8=1&& set `"FUTU_HISTORY_DIR=$futuDir`"&& cd /d `"$Repo`"&& .venv\Scripts\python.exe -X utf8 `"$Repo\server.py`" --host 127.0.0.1 --port $BackendPort >> `"$Logs\backend.log`" 2>> `"$Logs\backend.err.log`""
        $bgPid = Start-Detached $cmd $Repo 'backend'
        Set-Content -Path (Join-Path $Root 'backend.pid') -Value $bgPid -Encoding ASCII
        if (-not (Wait-Port $BackendPort 120)) { throw "Backend did not open $BackendPort; see $Logs\backend.err.log" }
        if (-not (Wait-Http "http://127.0.0.1:$BackendPort/health" 30 @(200))) { throw "Backend $BackendPort not healthy (HTTP 200 /health); see $Logs\backend.err.log" }
        if (-not (Wait-Http "http://127.0.0.1:$BackendPort/api/v1/autopilot/config" 30 @(200, 401, 403))) {
            throw "Backend $BackendPort has no /api/v1/autopilot/config route; see $Logs\backend.err.log"
        }
        Log "[backend] started (pid $bgPid) on 127.0.0.1:$BackendPort"
    }

    # 3b) Futu OpenD MCP adapter (optional). Started hidden only when .env holds
    # its token; otherwise skipped entirely, and the read-only ledger path works.
    $adapterToken = if ($DotEnv.ContainsKey('FUTU_OPEND_ADAPTER_TOKEN') -and $DotEnv['FUTU_OPEND_ADAPTER_TOKEN']) { $DotEnv['FUTU_OPEND_ADAPTER_TOKEN'] } else { '' }
    if ($adapterToken) {
        $adapterListen = if ($DotEnv.ContainsKey('FUTU_OPEND_ADAPTER_LISTEN') -and $DotEnv['FUTU_OPEND_ADAPTER_LISTEN']) { $DotEnv['FUTU_OPEND_ADAPTER_LISTEN'] } else { '127.0.0.1:7783' }
        $FutuPort = 7783
        if ($adapterListen -match ':(\d+)$') { $FutuPort = [int]$Matches[1] }
        if (Test-Listening $FutuPort) {
            Log "[futu-adapter] already running on 127.0.0.1:$FutuPort"
        } else {
            Rotate-Log (Join-Path $Logs 'futu-adapter.log')
            Rotate-Log (Join-Path $Logs 'futu-adapter.err.log')
            $cmd = "cmd.exe /c set PYTHONUTF8=1&& cd /d `"$Repo`"&& `"$Repo\.venv\Scripts\python.exe`" -X utf8 -m src.server.futu_opend_adapter >> `"$Logs\futu-adapter.log`" 2>> `"$Logs\futu-adapter.err.log`""
            Start-Detached $cmd $Repo 'futu-adapter' | Out-Null
            if (Wait-Port $FutuPort 20) {
                Log "[futu-adapter] started on 127.0.0.1:$FutuPort"
            } else {
                Log "[futu-adapter] did not open $FutuPort; see $Logs\futu-adapter.err.log (optional; backend continues, read-only ledger path still works)"
            }
        }
    } else {
        Log '[futu-adapter] not managed: FUTU_OPEND_ADAPTER_TOKEN is unset (read-only ledger path still works)'
    }

    # 4) Frontend (Vite dev server, proxies /api/v1 -> backend), 127.0.0.1:5173
    if (Test-Listening $FrontendPort) {
        Log "[web] already running on 127.0.0.1:$FrontendPort"
    } else {
        Rotate-Log (Join-Path $Logs 'frontend.log')
        Rotate-Log (Join-Path $Logs 'frontend.err.log')
        $cmd = "cmd.exe /c set VITE_PROXY_BACKEND=http://127.0.0.1:$BackendPort&& cd /d $Repo\web&& pnpm dev --host 127.0.0.1 --port $FrontendPort --strictPort >> $Logs\frontend.log 2>> $Logs\frontend.err.log"
        $bgPid = Start-Detached $cmd "$Repo\web" 'web'
        Set-Content -Path (Join-Path $Root 'frontend.pid') -Value $bgPid -Encoding ASCII
        if (-not (Wait-Port $FrontendPort 120)) { throw "Frontend did not open $FrontendPort; see $Logs\frontend.err.log" }
        if (-not (Wait-Http "http://127.0.0.1:$FrontendPort/" 30 @(200))) { throw "Frontend $FrontendPort not serving (HTTP 200 /); see $Logs\frontend.err.log" }
        Log "[web] started (pid $bgPid) on 127.0.0.1:$FrontendPort"
    }

    Log ''
    Log 'Aodink is up:'
    Log "  Web UI    : http://127.0.0.1:$FrontendPort/"
    Log "  Backend   : http://127.0.0.1:$BackendPort/health"
    Log "  Autopilot : http://127.0.0.1:$BackendPort/api/v1/autopilot/config"
    Log "  Postgres  : 127.0.0.1:$PgPort db=$DbName user=$DbUser"
    Log "  Redis     : 127.0.0.1:$RedisPort"
    Log "  Logs      : $Logs"
    exit 0
} catch {
    Log "[error] $($_.Exception.Message)"
    exit 1
}
