<#
.SYNOPSIS
    Registers (or updates) the per-user Task Scheduler entry that writes the weekly research review (H7, B3; c3reg).
.DESCRIPTION
    Same pattern as register_validator_task.ps1: standard user, no admin, no stored password, priority 7 (below
    normal), IgnoreNew. Once a week it first backs research.db up (tools/backup_research_db.py, a new
    backups\research-<UTC>.db every week, never deleted; log research-backup.log), then runs
    tools/brain_weekly_report.py, which reads the campaign and measurement state files of -Run read-only and writes
    one markdown file (with the backups' count, size and the drive's free space, a warning under 50 GB) into -Out.
    Output and tracebacks are appended to $LogDir\weekly-review.log (pythonw has no console).
    -DirectionShareMin has no default: its value is fixed by the c3 registration (the 0.3 of the brain README is a
    trial value). Dry run first:
        powershell -NoProfile -File C:/dev/auto/code/tools/register_weekly_review_task.ps1 -Out <folder> -DirectionShareMin <x> -WhatIf
    Remove: Unregister-ScheduledTask -TaskName qr-weekly-review -Confirm:$false
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [ValidateNotNullOrEmpty()][string]$TaskName = 'qr-weekly-review',
    [ValidateScript({ Test-Path -LiteralPath $_ -PathType Container })][string]$Project = 'C:\dev\auto\code',
    [ValidateScript({ Test-Path -LiteralPath $_ -PathType Container })][string]$Run = 'C:\dev\qr-data\run',
    [Parameter(Mandatory)][ValidateScript({ Test-Path -LiteralPath $_ -PathType Container })][string]$Out,
    [Parameter(Mandatory)][ValidateRange(0.0, 1.0)][double]$DirectionShareMin,
    [ValidateNotNullOrEmpty()][string]$LogDir = 'C:\dev\qr-data\logs',
    # the folder the review counts; backup_research_db.py always writes to <data root>\backups, so keep them equal
    [ValidateNotNullOrEmpty()][string]$BackupDir = 'C:\dev\qr-data\backups',
    [ValidateSet('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')][string]$DayOfWeek = 'Monday',
    [ValidatePattern('^([01][0-9]|2[0-3]):[0-5][0-9]$')][string]$At = '09:00'
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$python = Join-Path $Project '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $python)) { throw "pythonw.exe not found: $python (run uv sync first)" }
$repo = (Resolve-Path -LiteralPath $Project).Path.TrimEnd('\')
$target = (Resolve-Path -LiteralPath $Out).Path.TrimEnd('\')
if ($target -eq $repo -or $target.StartsWith("$repo\", [StringComparison]::OrdinalIgnoreCase)) {
    throw "-Out must lie outside the repository (a scheduled run must not rewrite committed files): $target"
}

$user = "$env:USERDOMAIN\$env:USERNAME"
# a trailing backslash before a closing quote would escape it (CommandLineToArgvW): every quoted path is trimmed
$runDir = (Resolve-Path -LiteralPath $Run).Path.TrimEnd('\')
$logs = $LogDir.TrimEnd('\')
$backups = $BackupDir.TrimEnd('\')
$logFile = Join-Path $logs 'weekly-review.log'
$share = $DirectionShareMin.ToString([Globalization.CultureInfo]::InvariantCulture)
# user decision 2026-12-11: a research.db backup first, then the review that reports the backups and the free space;
# nothing is ever deleted (the actions of a task run in order)
$backupArguments = "tools\backup_research_db.py --log-file `"$(Join-Path $logs 'research-backup.log')`""
$arguments = "tools\brain_weekly_report.py --run `"$runDir`" --out `"$target`" --direction-share-min $share " +
    "--backups `"$backups`" --log-file `"$logFile`""
$action = @(
    (New-ScheduledTaskAction -Execute $python -Argument $backupArguments -WorkingDirectory $Project),
    (New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $Project)
)
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $DayOfWeek -At $At
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Priority 7 `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1)
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

Write-Verbose "log: $logFile"
if ($PSCmdlet.ShouldProcess($TaskName, "Register per-user scheduled task: $backupArguments; then $arguments")) {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
        -Principal $principal -Description 'quant-research weekly research review (H7)' -Force |
        Select-Object TaskName, State
}
