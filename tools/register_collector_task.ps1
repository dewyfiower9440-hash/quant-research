<#
.SYNOPSIS
    Registers (or updates) the Task Scheduler entry that keeps the T0 collectors running.
.DESCRIPTION
    Default (and -Rollback): standard-user task (no admin, no stored password) that runs only while this user
    is logged on. Triggers: at logon, then repeated every $RepeatMinutes minute(s) so a crashed supervisor is
    restarted.
    -S4U (D1, ADR proposal G): the same action and settings, but the task runs whether or not the user is logged on
    (S4U logon, no stored password) and starts at boot instead of at logon. Registering it needs an elevated
    PowerShell. -Rollback puts the logged-on registration back.
    MultipleInstances=IgnoreNew plus the collectors' own instance locks prevent duplicates.
    Runs pythonw.exe (no console window); logs go to C:\dev\qr-data\logs\<role>.log.
    The interpreter is the collector environment built by tools\build_collector_env.ps1, not the project's
    .venv (v2.5 N01: a dependency added to .venv broke the running collectors for 53 hours).
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [ValidateNotNullOrEmpty()][string]$TaskName = 'qr-collector-supervisor',
    [ValidateScript({ Test-Path -LiteralPath $_ -PathType Container })][string]$Project = 'C:\dev\auto\code',
    [ValidateNotNullOrEmpty()][string]$EnvDir = 'C:\dev\qr-collector-env',
    [ValidateNotNullOrEmpty()][string]$LogDir = 'C:\dev\qr-data\logs',
    # Supervisor-death detection latency. 1 min is the Task Scheduler minimum; IgnoreNew makes ticks
    # free while the instance runs (2026-11-08 decision 6).
    [ValidateRange(1, 60)][int]$RepeatMinutes = 1,
    [switch]$S4U,
    [switch]$Rollback
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if ($S4U -and $Rollback) {
    throw '-S4U and -Rollback cannot be used together (-Rollback puts the logged-on registration back)'
}
$python = Join-Path $EnvDir 'Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw "pythonw.exe not found: $python (run tools\build_collector_env.ps1 first)"
}
if ($S4U -and -not $WhatIfPreference) {
    $identity = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    if (-not $identity.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw '-S4U needs an elevated PowerShell (Run as administrator); nothing was registered'
    }
}
Write-Output "collector interpreter: $python"

$user = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute $python `
    -Argument "-m quant_research.capture.run supervisor --log-dir `"$LogDir`"" `
    -WorkingDirectory $Project
# F-006: a repetition attached to an at-logon trigger only starts after the next logon, so a crash
# right after registration was never restarted. A time trigger repeating every $RepeatMinutes (no end)
# starts immediately and survives reboots; the at-logon (or, with -S4U, at-startup) trigger starts the
# collectors right away.
$repeating = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes $RepeatMinutes)
if ($S4U) {
    $first = New-ScheduledTaskTrigger -AtStartup
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType S4U -RunLevel Limited
    $mode = 'S4U: runs whether or not the user is logged on, starts at boot'
} else {
    $first = New-ScheduledTaskTrigger -AtLogOn -User $user
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    $mode = if ($Rollback) { 'rollback to Interactive: runs only while the user is logged on' } else { 'Interactive: runs only while the user is logged on' }
}
Write-Output "logon mode: $mode"
$trigger = @($first, $repeating)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

$what = if ($S4U) { 'Register S4U scheduled task (admin)' } else { 'Register per-user scheduled task' }
if ($PSCmdlet.ShouldProcess($TaskName, $what)) {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
        -Principal $principal -Description 'quant-research T0 raw capture supervisor (plan step 10, ADR-008)' -Force |
        Select-Object TaskName, State
}
