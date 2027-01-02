# Register Aodink's Windows Task Scheduler tasks / 注册 Aodink 计划任务
# Usage / 用法 (elevated PowerShell / 管理员 PowerShell):
#   powershell -ExecutionPolicy Bypass -File scripts\ops\windows\install-aodink-tasks.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\ops\windows\install-aodink-tasks.ps1 -DryRun
# Tasks / 任务:
#   Aodink-Services        at logon, starts PG/Redis/backend/frontend hidden
#   Aodink-Autopilot-HK    every 5 min, 09:25-16:15 local (HK session window)
#   Aodink-Autopilot-US    every 5 min, 21:25-05:05 local (US winter/summer window)
#   Aodink-Ledger-Sync     daily 17:10 local (ledger reconciliation)
#   Aodink-Prune-Runs      weekly Sunday 04:10 local (prune old run detail)
# Wrappers precheck the exchange calendar with scripts\ops\check_trading_day.py,
# so a holiday skips selection and only runs the lightweight ledger sync.
# Actions go through wscript.exe //B //Nologo on the .vbs launchers, so no
# console window appears and no secrets are stored in task arguments.
param(
    [string]$Repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..')).Path,
    [string]$Root = $(if ($env:AODINK_NATIVE_ROOT) { $env:AODINK_NATIVE_ROOT } else { 'D:\Aodink-native' }),
    [string]$OwnerId = $(if ($env:AODINK_OWNER_ID) { $env:AODINK_OWNER_ID } else { 'local-dev-user' }),
    [string]$TaskUser = "$env:USERDOMAIN\$env:USERNAME",
    [int]$IntervalMinutes = 5,
    [switch]$DryRun
)
$ErrorActionPreference = 'Stop'
$WindowsDir = Join-Path $Repo 'scripts\ops\windows'
$Wscript = Join-Path $env:SystemRoot 'System32\wscript.exe'

function New-RepetitionTrigger([string]$At, [TimeSpan]$Duration) {
    $daily = New-ScheduledTaskTrigger -Daily -At $At
    $once = New-ScheduledTaskTrigger -Once -At ([datetime]$At) -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes) -RepetitionDuration $Duration
    $daily.Repetition = $once.Repetition
    return $daily
}

function New-WscriptAction([string]$Script, [string[]]$ScriptArgs) {
    $argLine = @('//B', '//Nologo', "`"$Script`"") + $ScriptArgs
    return New-ScheduledTaskAction -Execute $Wscript -Argument ($argLine -join ' ') -WorkingDirectory $Repo
}

$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
$principal = New-ScheduledTaskPrincipal -UserId $TaskUser -LogonType Interactive -RunLevel Limited

$tasks = @(
    @{
        Name = 'Aodink-Services'
        Action = New-WscriptAction (Join-Path $WindowsDir 'start-services.vbs') @(
            '--repo', "`"$Repo`"", '--root', "`"$Root`""
        )
        Triggers = @(New-ScheduledTaskTrigger -AtLogOn -User $TaskUser)
    },
    @{
        Name = 'Aodink-Autopilot-HK'
        Action = New-WscriptAction (Join-Path $WindowsDir 'run-autopilot.vbs') @(
            '--market', 'hk', '--trigger', 'scheduled', '--owner-id', "`"$OwnerId`"",
            '--home', "`"$Root`"", '--repo', "`"$Repo`""
        )
        Triggers = @(New-RepetitionTrigger '09:25' (New-TimeSpan -Hours 6 -Minutes 50))
    },
    @{
        Name = 'Aodink-Autopilot-US'
        Action = New-WscriptAction (Join-Path $WindowsDir 'run-autopilot.vbs') @(
            '--market', 'us', '--trigger', 'scheduled', '--owner-id', "`"$OwnerId`"",
            '--home', "`"$Root`"", '--repo', "`"$Repo`""
        )
        Triggers = @(New-RepetitionTrigger '21:25' (New-TimeSpan -Hours 7 -Minutes 40))
    },
    @{
        Name = 'Aodink-Ledger-Sync'
        Action = New-WscriptAction (Join-Path $WindowsDir 'run-ledger-sync.vbs') @(
            '--market', 'all', '--owner-id', "`"$OwnerId`"",
            '--home', "`"$Root`"", '--repo', "`"$Repo`""
        )
        Triggers = @(New-ScheduledTaskTrigger -Daily -At '17:10')
    },
    @{
        Name = 'Aodink-Prune-Runs'
        Action = New-WscriptAction (Join-Path $WindowsDir 'run-prune-runs.vbs') @(
            '--owner-id', "`"$OwnerId`"",
            '--home', "`"$Root`"", '--repo', "`"$Repo`""
        )
        Triggers = @(New-ScheduledTaskTrigger -Weekly -DaysOfWeek Sunday -At '04:10')
    }
)

foreach ($task in $tasks) {
    if ($DryRun) {
        Write-Host ("[dry-run] {0}: {1} {2}" -f $task.Name, $task.Action.Execute, $task.Action.Arguments)
        continue
    }
    Register-ScheduledTask -TaskName $task.Name -Action $task.Action -Trigger $task.Triggers `
        -Settings $settings -Principal $principal -Force | Out-Null
    Write-Host "[installed] $($task.Name)"
}
