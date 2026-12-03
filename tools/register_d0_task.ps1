<#
.SYNOPSIS
    Moves the D0 collector tasks (qr-d0-1m, -1h, -1d, -upbit-sec, and the repository-only -ext and
    -binance-contract-ls) to the repository's D0 package, or back (-Rollback leaves the two new tasks disabled).
    qr-d0-ext (data expansion 2) replaces qr-d0-bithumb-wallet: a task of that name is disabled, not re-registered.
.DESCRIPTION
    The tasks keep their names, start times, repetition, S4U logon (they run whether or not the user is logged
    on) and settings. Only what they run changes:
        default    <EnvDir>\Scripts\python.exe -m quant_research.d0.cli --once <job>   (working directory: Project)
        -Rollback  <OldProject>\.venv\Scripts\python.exe -m d0.cli --once <job>        (working directory: OldProject)
    Order, so that two collectors never run side by side: disable the tasks, wait until no instance is
    running (a running instance is never killed), then register each task again under the same name (-Force
    replaces the definition and enables it).
    The interpreter is a D0 environment of its own (default C:\dev\qr-d0-env): not the project's .venv, where
    `uv sync` / `uv add` would change packages under a running job (v2.5 N01), and not the T0 collector's
    environment. It holds a copy of the package (not an editable install), so the working tree of the
    repository is never what a job runs; <EnvDir>\_build_sha.txt names the installed commit (a missing file is
    a warning, not a failure). How to build it: docs\d0.md. This script builds nothing.
    Run it yourself in PowerShell; try -WhatIf first. Times are local time (KST).
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [ValidateScript({ Test-Path -LiteralPath $_ -PathType Container })][string]$Project = 'C:\dev\auto\code',
    [ValidateNotNullOrEmpty()][string]$EnvDir = 'C:\dev\qr-d0-env',
    [ValidateNotNullOrEmpty()][string]$OldProject = 'C:\dev\auto\code-d0',
    # How long to wait for running instances after disabling (upbit-sec may run for up to 10 minutes).
    [ValidateRange(0, 7200)][int]$WaitSeconds = 900,
    # The live tasks are qr-d0-*. Another prefix exists for tests only: they must never address the live tasks.
    [ValidatePattern('^[A-Za-z0-9-]+$')][string]$TaskPrefix = 'qr-d0',
    [switch]$Rollback
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($Rollback) {
    $python = Join-Path $OldProject '.venv\Scripts\python.exe'
    $module = 'd0.cli'
    $workDir = $OldProject
    $hint = "the collector outside the repository is gone: $OldProject"
} else {
    $python = Join-Path $EnvDir 'Scripts\python.exe'
    $module = 'quant_research.d0.cli'
    $workDir = $Project
    $hint = 'build the D0 environment first (docs\d0.md, "Switch the tasks")'
}
if (-not (Test-Path -LiteralPath $python)) {
    throw "python.exe not found: $python ($hint)"
}
Write-Output "d0 interpreter: $python"
if (-not $Rollback) {
    # A copied install has no checkout: the part headers take their git_sha from this file (docs\d0.md).
    $buildSha = Join-Path $EnvDir '_build_sha.txt'
    # The rule of store.build_sha, byte for byte, so that this script never calls a file good that the collector
    # reads as nothing: an optional UTF-8 byte order mark is dropped, the rest is read as text, and the WHOLE
    # file (white space around it aside) must be 40 hex digits. Get-Content is not used: it also decodes UTF-16
    # (what `git rev-parse HEAD > file` writes in Windows PowerShell 5.1), which the collector cannot read.
    # A missing, empty or malformed file is a warning, never a failure (the collector then reads a checkout's
    # .git, and writes null when there is none).
    $whole = $null
    if (Test-Path -LiteralPath $buildSha -PathType Leaf) {
        $bytes = [System.IO.File]::ReadAllBytes($buildSha)
        $skip = 0
        if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) { $skip = 3 }
        $strict = [System.Text.UTF8Encoding]::new($false, $true)  # throws on bytes that are not UTF-8
        try {
            $whole = $strict.GetString($bytes, $skip, $bytes.Length - $skip).Trim()
        } catch [System.ArgumentException] {
            $whole = $null  # not UTF-8 text: not a commit id
        }
    }
    if ($null -ne $whole -and $whole -cmatch '^[0-9a-fA-F]{40}$') {
        Write-Output "d0 build: $($whole.ToLowerInvariant())"
    } elseif (Test-Path -LiteralPath $buildSha -PathType Leaf) {
        Write-Warning "$buildSha does not hold a commit id (40 hex digits): the part headers will carry git_sha null. Write the installed commit there (docs\d0.md, 'Switch the tasks')."
    } else {
        Write-Warning "no $buildSha : the part headers will carry git_sha null. Write the installed commit there (docs\d0.md, 'Switch the tasks')."
    }
}

$forever = New-TimeSpan -Days 3650
$jobs = @(
    [pscustomobject]@{ Name = "$TaskPrefix-1m"; Job = '1m'
        Trigger = New-ScheduledTaskTrigger -Once -At '00:00:05' -RepetitionInterval (New-TimeSpan -Minutes 1) -RepetitionDuration $forever }
    [pscustomobject]@{ Name = "$TaskPrefix-1h"; Job = '1h'
        Trigger = New-ScheduledTaskTrigger -Once -At '00:07:15' -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration $forever }
    [pscustomobject]@{ Name = "$TaskPrefix-1d"; Job = '1d'
        Trigger = New-ScheduledTaskTrigger -Daily -At '09:17:15' }
    [pscustomobject]@{ Name = "$TaskPrefix-upbit-sec"; Job = 'upbit-sec'
        Trigger = New-ScheduledTaskTrigger -Once -At '00:00:30' -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration $forever }
)
# Data expansion 1 and 2: two hourly jobs of the repository package only (the collector outside the repository has
# neither). hh:22:15 and hh:37:15 share their minute with qr-d0-1m alone (KST is a whole-hour offset of UTC).
# Data expansion 2: the bundle `ext` (bithumb-wallet, the keyed upbit-wallet, deribit-rv and the Coinalyze minute
# liquidations, each by its own rhythm: quant_research.d0.jobs.ext_due) takes the place of the bithumb-wallet task
# at the same minute, so the number of tasks stays six.
$newJobs = @(
    [pscustomobject]@{ Name = "$TaskPrefix-ext"; Job = 'ext'
        Trigger = New-ScheduledTaskTrigger -Once -At '00:22:15' -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration $forever }
    [pscustomobject]@{ Name = "$TaskPrefix-binance-contract-ls"; Job = 'binance-contract-ls'
        Trigger = New-ScheduledTaskTrigger -Once -At '00:37:15' -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration $forever }
)
# A task of a retired name is disabled with the others and never registered again (ext runs its job): otherwise
# Bithumb would be collected twice. Delete it by hand once the new tasks run (docs\d0.md).
$retired = @("$TaskPrefix-bithumb-wallet")
Write-Output "retired (replaced by $TaskPrefix-ext; disabled if present, not registered again): $($retired -join ', ')"
if ($Rollback) {
    # Disabled with the others in step 1 and not registered again: the old collector cannot run them.
    $leftOff = @($newJobs | ForEach-Object { $_.Name })
    $names = @(@($jobs + $newJobs) | ForEach-Object { $_.Name }) + $retired
    Write-Output "left disabled (no such job outside the repository): $($leftOff -join ', ')"
} else {
    $jobs = @($jobs + $newJobs)
    $names = @($jobs | ForEach-Object { $_.Name }) + $retired
}
$planned = @($jobs | ForEach-Object { $_.Name })  # what this run registers
foreach ($j in $jobs) {
    Write-Output "$($j.Name): -m $module --once $($j.Job)"
}

# 1. Disable what exists, so nothing new starts while the definitions change.
$existing = @(Get-ScheduledTask -ErrorAction SilentlyContinue | Where-Object { $names -contains $_.TaskName })
foreach ($task in $existing) {
    if ($PSCmdlet.ShouldProcess($task.TaskName, 'Disable scheduled task')) {
        Disable-ScheduledTask -TaskName $task.TaskName | Out-Null
    }
}

# 2. Wait for running instances to end. Never kill one: a D0 run writes its part files and cursors at the end.
if ($existing.Count -gt 0 -and $PSCmdlet.ShouldProcess(($names -join ', '), 'Wait for running instances to end')) {
    $deadline = (Get-Date).AddSeconds($WaitSeconds)
    while ($true) {
        $running = @(Get-ScheduledTask | Where-Object { $names -contains $_.TaskName -and $_.State -eq 'Running' })
        if ($running.Count -eq 0) { break }
        if ((Get-Date) -ge $deadline) {
            $busy = ($running | ForEach-Object { $_.TaskName }) -join ', '
            throw "still running after $WaitSeconds s: $busy. Nothing was re-registered and the tasks are DISABLED. Run this script again when they have ended, or undo with: Get-ScheduledTask $TaskPrefix-* | Enable-ScheduledTask"
        }
        Start-Sleep -Seconds 5
    }
}

# 3. Register each task again under its own name (-Force replaces the definition and enables the task).
$user = "$env:USERDOMAIN\$env:USERNAME"
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType S4U -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2)
$registered = @()
try {
    foreach ($j in $jobs) {
        $arguments = "-m $module --once $($j.Job)"
        $action = New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $workDir
        if ($PSCmdlet.ShouldProcess($j.Name, 'Register scheduled task')) {
            Register-ScheduledTask -TaskName $j.Name -Action $action -Trigger $j.Trigger -Settings $settings `
                -Principal $principal -Description "D0 collector ($arguments)" -Force | Out-Null
            $registered += $j.Name
        }
    }
} catch {
    # Step 1 disabled every task: a failure here must not leave them silently off (nothing would be collected).
    $left = @($planned | Where-Object { $registered -notcontains $_ })
    $done = if ($registered.Count -gt 0) { $registered -join ', ' } else { 'none' }
    throw ("registering failed: $($_.Exception.Message) " +
        "Registered and enabled with the new definition: $done. " +
        "NOT registered and still DISABLED: $($left -join ', '). Nothing is collected for those jobs. " +
        "Fix the cause and run this script again, or turn the old definitions back on with: " +
        "Get-ScheduledTask $TaskPrefix-* | Enable-ScheduledTask")
}

# 4. Show where the tasks ended up.
if ($registered.Count -gt 0) {
    Get-ScheduledTask | Where-Object { $planned -contains $_.TaskName } | Select-Object TaskName, State
}
