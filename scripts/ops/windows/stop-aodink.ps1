# Aodink Windows native stopper / Aodink Windows 原生停止脚本
# Usage / 用法:
#   powershell -ExecutionPolicy Bypass -File scripts\ops\windows\stop-aodink.ps1 [-Repo <path>] [-Root <path>]
# Reverse order / 反序停止: frontend -> backend -> redis -> postgres.
# Idempotent / 幂等: a component that is not listening is skipped. PID files hold a
# bare PID; a recorded PID is trusted only while it owns the port or is an
# ancestor of the process listening on it, so a recycled PID is never killed.
param(
    [string]$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path,
    [string]$Root = $(if ($env:AODINK_NATIVE_ROOT) { $env:AODINK_NATIVE_ROOT } else { 'D:\Aodink-native' }),
    [int]$PgPort = 5433,
    [int]$RedisPort = 6379,
    [int]$BackendPort = 8000,
    [int]$FrontendPort = 5173,
    [string]$DbUser = 'postgres',
    [string]$DbName = 'aodink',
    # Diagnostic used by the ops tests: check one PID's ownership and exit
    # without stopping anything.
    [int]$VerifyPid = 0,
    [string]$VerifyRole = ''
)
$script:failed = $false
$Logs = Join-Path $Root 'logs'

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

function Test-Listening([int]$Port) {
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
        if ($iar.AsyncWaitHandle.WaitOne(300)) { $client.EndConnect($iar); return $true }
        return $false
    } catch { return $false } finally { $client.Close() }
}

function Wait-Closed([int]$Port, [int]$TimeoutSec) {
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    while ((Get-Date) -lt $deadline) {
        if (-not (Test-Listening $Port)) { return $true }
        Start-Sleep -Milliseconds 300
    }
    return $false
}

function Read-PidFile([string]$Path) {
    if (-not (Test-Path $Path)) { return 0 }
    $text = Get-Content -Path $Path -Raw -ErrorAction SilentlyContinue
    $digits = ("$text" -replace '\D', '')
    $value = 0
    if ($digits -and [int]::TryParse($digits, [ref]$value)) { return $value }
    return 0
}

function Get-ProcessParents([int]$ProcessId) {
    $parents = @()
    $current = $ProcessId
    for ($depth = 0; $depth -lt 8; $depth++) {
        $proc = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId=$current" -ErrorAction SilentlyContinue
        if (-not $proc) { break }
        $parent = [int]$proc.ParentProcessId
        if ($parent -le 0 -or $parents -contains $parent) { break }
        $parents += $parent
        $current = $parent
    }
    return $parents
}

function Get-ListenerPids([int]$Port) {
    $connections = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue
    $pids = @()
    foreach ($conn in @($connections)) {
        if ($conn.OwningProcess -and $conn.OwningProcess -ne $PID) { $pids += [int]$conn.OwningProcess }
    }
    return @($pids | Sort-Object -Unique)
}

function Test-PathMention([string]$Text, [string]$Path) {
    if (-not $Text -or -not $Path) { return $false }
    $norm = $Path.TrimEnd('\', '/')
    $pattern = '(?i)(?<![A-Za-z0-9_.-])' + [regex]::Escape($norm) + '(?![A-Za-z0-9_.-])'
    return $Text -match $pattern
}

function Get-FutuArgTokens([string]$Line) {
    # Tokenize a Windows command line on double quotes and whitespace; the
    # tokens are compared by position, not by a substring of the whole line.
    $tokens = New-Object System.Collections.Generic.List[string]
    $current = ''
    $inQuote = $false
    $started = $false
    foreach ($ch in $Line.ToCharArray()) {
        if ($ch -eq '"') { $inQuote = -not $inQuote; $started = $true; continue }
        if (-not $inQuote -and [char]::IsWhiteSpace($ch)) {
            if ($started) { $tokens.Add($current); $current = ''; $started = $false }
            continue
        }
        $current += $ch
        $started = $true
    }
    if ($started) { $tokens.Add($current) }
    return $tokens.ToArray()
}

function Test-FutuModuleTokens([string[]]$Tokens, [int]$Start) {
    # Scan Python interpreter options by position until -m, and accept only
    # the exact adapter module. -c or any script/positional is a refusal.
    $i = $Start
    while ($i -lt $Tokens.Count) {
        $token = [string]$Tokens[$i]
        if ($token -eq '-m') {
            return ($i + 1 -lt $Tokens.Count) -and ($Tokens[$i + 1] -ceq 'src.server.futu_opend_adapter')
        }
        if ($token -eq '-c' -or $token -match '^-c.+') { return $false }
        if ($token -match '^(-X|-W|--check-hash-based-pycs)$') {
            if ($i + 1 -ge $Tokens.Count) { return $false }
            $i += 2
            continue
        }
        if ($token -match '^-X.+$' -or $token -match '^-W.+$' -or $token -match '^--check-hash-based-pycs=.+$') {
            $i += 1
            continue
        }
        if ($token -match '^-[BEqsSOIvduP]+$') {
            $i += 1
            continue
        }
        return $false
    }
    return $false
}

function Test-FutuModuleArgs([string]$ArgLine, [string]$VenvPy, [string]$VenvPyW) {
    # The adapter launch this repo starts: its own venv python (or pythonw)
    # followed by interpreter options and exactly -m src.server.futu_opend_adapter.
    $tokens = @(Get-FutuArgTokens $ArgLine)
    if ($tokens.Count -lt 1) { return $false }
    $base = $VenvPy
    for ($depth = 0; $depth -lt 3; $depth++) { $base = [IO.Path]::GetDirectoryName($base) }
    $raw = [string]$tokens[0]
    if (-not [IO.Path]::IsPathRooted($raw)) { $raw = Join-Path $base $raw }
    try { $exePath = [IO.Path]::GetFullPath($raw.Replace('/', '\')) } catch { return $false }
    if (-not ($exePath -ieq $VenvPy -or $exePath -ieq $VenvPyW)) { return $false }
    return (Test-FutuModuleTokens $tokens 1)
}

function Get-NormalizedExePath([string]$Path) {
    if (-not $Path) { return '' }
    try { return [IO.Path]::GetFullPath($Path.Replace('/', '\')) } catch { return '' }
}

function Test-AodinkProcess([int]$ProcessId, [string]$Role) {
    $proc = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId=$ProcessId" -ErrorAction SilentlyContinue
    if (-not $proc) { return $false }
    $name = [string]$proc.Name
    $cmd = [string]$proc.CommandLine
    $exe = [string]$proc.ExecutablePath
    if (-not $cmd) { return $false }
    if ($name -notmatch '^(python|pythonw|node|cmd|pnpm|redis-server)(\.exe)?$') { return $false }
    switch ($Role) {
        'web' {
            $owned = (Test-PathMention $cmd $Repo) -or (Test-PathMention $exe $Repo)
            return $owned -and ($cmd -match 'vite|pnpm')
        }
        'backend' {
            if (Test-PathMention ($cmd.Replace('/', '\')) (Join-Path $Repo 'server.py')) { return $true }
            # Older launchers passed a bare script name after changing directory.
            if ($cmd -notmatch '(?:^|\s)(?:"server\.py"|server\.py)(?=\s|$)') { return $false }
            foreach ($parentId in Get-ProcessParents $ProcessId) {
                $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$parentId" -ErrorAction SilentlyContinue
                if (Test-PathMention $parent.CommandLine $Repo) { return $true }
            }
            return $false
        }
        'redis' {
            $owned = (Test-PathMention $cmd $Root) -or (Test-PathMention $exe $Root)
            return $owned -and (($cmd -match 'redis-server') -or ($exe -match 'redis-server'))
        }
        'futu' {
            $venvPy = [IO.Path]::GetFullPath((Join-Path $Repo '.venv\Scripts\python.exe'))
            $venvPyW = [IO.Path]::GetFullPath((Join-Path $Repo '.venv\Scripts\pythonw.exe'))
            # The listener itself must be running the adapter module: its own
            # command line is parsed by position, never by substring.
            $ownTokens = @(Get-FutuArgTokens $cmd)
            $ownModule = ($ownTokens.Count -gt 1) -and (Test-FutuModuleTokens $ownTokens 1)
            $selfNorm = Get-NormalizedExePath $exe
            $selfVenv = ($selfNorm -ieq $venvPy) -or ($selfNorm -ieq $venvPyW)
            if ($selfVenv -and (Test-FutuModuleArgs $cmd $venvPy $venvPyW)) { return $true }
            # A listener whose own executable is not our venv python must still
            # run the module (token 0 there is the base interpreter the venv
            # launcher started); only then may a real venv parent confirm it.
            if (-not $ownModule) { return $false }
            foreach ($parentId in Get-ProcessParents $ProcessId) {
                $parent = Get-CimInstance Win32_Process -Filter "ProcessId=$parentId" -ErrorAction SilentlyContinue
                if (-not $parent) { continue }
                $parentNorm = Get-NormalizedExePath ([string]$parent.ExecutablePath)
                if (($parentNorm -ieq $venvPy) -or ($parentNorm -ieq $venvPyW)) {
                    if (Test-FutuModuleArgs ([string]$parent.CommandLine) $venvPy $venvPyW) { return $true }
                }
            }
            return $false
        }
        default { return $false }
    }
}

function Stop-Port([int]$Port, [string]$Name, [string]$PidFile, [string]$Role) {
    $listeners = @(Get-ListenerPids $Port)
    $recorded = Read-PidFile $PidFile
    $targets = @()
    if ($listeners.Count -gt 0) {
        $targets += $listeners
        if ($recorded -gt 0 -and $recorded -ne $PID) {
            $isOwner = $listeners -contains $recorded
            $ancestor = $false
            if (-not $isOwner) {
                foreach ($listener in $listeners) {
                    if ((Get-ProcessParents $listener) -contains $recorded) { $ancestor = $true; break }
                }
            }
            if ($isOwner -or $ancestor) { $targets += $recorded }
        }
    }
    $stopped = $false
    foreach ($procId in ($targets | Sort-Object -Unique)) {
        if (-not (Test-AodinkProcess $procId $Role)) {
            Write-Host "[$Name] refusing to stop pid $procId on port ${Port}: not an Aodink process"
            continue
        }
        & taskkill.exe /PID $procId /T /F 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) { $stopped = $true; Write-Host "[$Name] stopped pid $procId" }
    }
    if (Test-Path $PidFile) { Remove-Item $PidFile -ErrorAction SilentlyContinue }
    if ($listeners.Count -eq 0 -and -not $stopped) { Write-Host "[$Name] not running on port $Port" }
    if (-not (Wait-Closed $Port 15)) {
        $left = @(Get-ListenerPids $Port)
        foreach ($procId in $left) {
            if (-not (Test-AodinkProcess $procId $Role)) {
                Write-Host "[$Name] refusing to stop pid $procId on port ${Port}: not an Aodink process"
                continue
            }
            & taskkill.exe /PID $procId /T /F 2>$null | Out-Null
        }
        if (-not (Wait-Closed $Port 10)) {
            Write-Host "[$Name] FAILED: port $Port still listening"
            $script:failed = $true
        }
    }
}

if ($VerifyPid -gt 0) {
    if (Test-AodinkProcess $VerifyPid $VerifyRole) { Write-Output 'AODINK_PROCESS'; exit 0 }
    Write-Output 'NOT_AODINK_PROCESS'
    exit 1
}

# 5) Futu OpenD adapter (optional): stopped only when .env holds its token.
$adapterToken = if ($DotEnv.ContainsKey('FUTU_OPEND_ADAPTER_TOKEN') -and $DotEnv['FUTU_OPEND_ADAPTER_TOKEN']) { $DotEnv['FUTU_OPEND_ADAPTER_TOKEN'] } else { '' }
if ($adapterToken) {
    $adapterListen = if ($DotEnv.ContainsKey('FUTU_OPEND_ADAPTER_LISTEN') -and $DotEnv['FUTU_OPEND_ADAPTER_LISTEN']) { $DotEnv['FUTU_OPEND_ADAPTER_LISTEN'] } else { '127.0.0.1:7783' }
    $FutuPort = 7783
    if ($adapterListen -match ':(\d+)$') { $FutuPort = [int]$Matches[1] }
    if (Test-Listening $FutuPort) {
        Stop-Port $FutuPort 'futu-adapter' (Join-Path $Root 'futu-adapter.pid') 'futu'
    } else {
        Write-Host "[futu-adapter] not running on port $FutuPort"
    }
} else {
    Write-Host '[futu-adapter] not managed (FUTU_OPEND_ADAPTER_TOKEN unset)'
}

# 4) Frontend
Stop-Port $FrontendPort 'web' (Join-Path $Root 'frontend.pid') 'web'

# 3) Backend
Stop-Port $BackendPort 'backend' (Join-Path $Root 'backend.pid') 'backend'

# 2) Redis: confirm every listener on the port belongs to this Aodink install
# before asking it to shut down; fall back to the guarded listener stop.
if (Test-Listening $RedisPort) {
    $redisPids = @(Get-ListenerPids $RedisPort)
    $redisOwned = $redisPids.Count -gt 0
    foreach ($procId in $redisPids) {
        if (-not (Test-AodinkProcess $procId 'redis')) {
            Write-Host "[redis] refusing to stop pid $procId on port ${RedisPort}: not an Aodink process"
            $redisOwned = $false
        }
    }
    if (-not $redisOwned) {
        Write-Host "[redis] FAILED: port $RedisPort is held by a process outside $Root"
        $script:failed = $true
    } else {
        $redisCli = Join-Path $Root 'redis\redis-cli.exe'
        $stopArgs = @('-h', '127.0.0.1', '-p', "$RedisPort")
        if ($DotEnv.ContainsKey('REDIS_PASSWORD') -and $DotEnv['REDIS_PASSWORD']) {
            $stopArgs += @('-a', $DotEnv['REDIS_PASSWORD'], '--no-auth-warning')
        }
        $stopArgs += @('shutdown', 'nosave')
        & $redisCli @stopArgs 2>$null | Out-Null
        if (Wait-Closed $RedisPort 10) {
            Write-Host '[redis] stopped'
        } else {
            Stop-Port $RedisPort 'redis' (Join-Path $Root 'redis.pid') 'redis'
        }
    }
} else {
    Write-Host "[redis] not running on port $RedisPort"
}

# 1) PostgreSQL: pg_ctl fast stop shuts the data directory down cleanly
if (Test-Listening $PgPort) {
    & (Join-Path $Root 'pgsql\bin\pg_ctl.exe') -D (Join-Path $Root 'pgdata') -m fast stop 2>&1 | Out-Host
    if ($LASTEXITCODE -ne 0) { Write-Host "[pg] pg_ctl stop exit $LASTEXITCODE" }
    if (Wait-Closed $PgPort 30) {
        Write-Host '[pg] stopped'
    } else {
        Write-Host "[pg] FAILED: port $PgPort still listening"
        $script:failed = $true
    }
} else {
    Write-Host "[pg] not running on port $PgPort"
}

if ($script:failed) { exit 1 }
exit 0
