<#
.SYNOPSIS
    Registers (or updates) the per-user Task Scheduler entry that writes the weekly research review (H7, B3; c3reg).
.DESCRIPTION
    Same pattern as register_validator_task.ps1: standard user, no admin, no stored password, priority 7 (below
    normal), IgnoreNew. Once a week it runs tools/brain_weekly_report.py, which reads the campaign and measurement
    state files of -Run read-only and writes one markdown file (and the week's type counts) into -Out. Output and
    tracebacks are appended to $LogDir\weekly-review.log (pythonw has no console).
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
$logFile = Join-Path $LogDir 'weekly-review.log'
$share = $DirectionShareMin.ToString([Globalization.CultureInfo]::InvariantCulture)
$arguments = "tools\brain_weekly_report.py --run `"$Run`" --out `"$target`" --direction-share-min $share " +
    "--log-file `"$logFile`""
$action = New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $Project
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $DayOfWeek -At $At
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Priority 7 `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1)
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

Write-Verbose "log: $logFile"
if ($PSCmdlet.ShouldProcess($TaskName, "Register per-user scheduled task: $arguments")) {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
        -Principal $principal -Description 'quant-research weekly research review (H7)' -Force |
        Select-Object TaskName, State
}
