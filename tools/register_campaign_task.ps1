<#
.SYNOPSIS
    Registers (or updates) the per-user Task Scheduler entry that runs an autonomous research campaign (v2.2 B9/B10).
.DESCRIPTION
    Same pattern as register_bulk_extras_task.ps1 (ADR-014): standard user, no admin, no stored password,
    priority 7 (below normal), repeats every $RepeatMinutes minutes for $Days days, IgnoreNew.
    tools/run_campaign.py saves its state after every batch (qr-data/run/campaign-<run>.json), so each tick resumes
    the same --run-id where the last one stopped: after the research gate (exit 3), a reboot or the session's memory
    reaper. A tick that finds another research process (run/research.lock) exits 2 and the next tick tries again.
    v2.3 (ADR-049): with -Grid preregistered (default) the campaign never ends 'exhausted'; when its cells are used
    it opens the next round (reopened data_missing cells, the next grid group) and only a round with nothing to
    open ends the tick as waiting_data; the next tick computes the round again (new data from qr-data-queue).
    Candidates go to the validator outbox at the end of every tick (register_validator_task.ps1 judges them).
    Each tick runs at most $MaxHours hours and appends its output (refusals, gate stops, tracebacks) to
    $LogDir\campaign-<run>.log. Stop early: create qr-data\run\STOP-campaign.
    The default run id c2 is the v2.4 campaign (ADR-051..055: -SpaceVersion 3 = lookback caps, funding required,
    model cells, regime gates); the S3 verdicts of c1 are added to its null bar. c1 itself is finished: resume it
    only with -RunId c1 -SpaceVersion 2 (a state file never resumes under another space version).
    -Grid cli runs only -Timeframes / -TopM / -Windows (plain text lists, comma or space separated, because
    `powershell -File` does not parse arrays):
        powershell -NoProfile -File C:/dev/auto/code/tools/register_campaign_task.ps1 -WhatIf
    Every value is checked here, at registration, not later inside a silent pythonw run.
    Remove when done: Unregister-ScheduledTask -TaskName qr-campaign -Confirm:$false
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    [ValidateNotNullOrEmpty()][string]$TaskName = 'qr-campaign',
    [ValidatePattern('^[A-Za-z0-9_-]{1,32}$')][string]$RunId = 'c2',
    [ValidateSet('preregistered', 'cli')][string]$Grid = 'preregistered',
    [ValidateSet(2, 3, 5)][int]$SpaceVersion = 3,
    # c3prep / fundfix 8-c: the campaign tool's selection flags. Left out, the v2 / v3 spaces get raw (c1 / c2
    # resume as they ran); the v5 spaces (c3) must name it, since the tool's own default is residual (ADR-078) and
    # a silent raw would pile trials of the wrong selection into the pooled N (fundfix review).
    [ValidateSet('raw', 'residual')][string]$SelectionSr,
    [ValidateSet('r0', 'r1', 'r2')][string]$Stage1Rule = 'r0',
    [ValidateSet('funnel', 'f1b')][string]$SelectionRule = 'funnel',
    [ValidateScript({ Test-Path -LiteralPath $_ -PathType Container })][string]$Project = 'C:\dev\auto\code',
    [ValidateNotNullOrEmpty()][string]$Timeframes = '4h,1d',
    [ValidateNotNullOrEmpty()][string]$TopM = '100',
    [ValidateNotNullOrEmpty()][string]$Windows = 'w1,w2',
    [ValidateNotNullOrEmpty()][string]$LogDir = 'C:\dev\qr-data\logs',
    [ValidateRange(10, 1440)][int]$RepeatMinutes = 60,
    [ValidateRange(1, 90)][int]$Days = 30,
    [ValidateRange(0.5, 24)][double]$MaxHours = 6,
    [ValidateRange(1, 8)][int]$PolarsThreads = 2
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$python = Join-Path $Project '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $python)) { throw "pythonw.exe not found: $python (run uv sync first)" }

function Split-List {
    [OutputType([string[]])]
    param([Parameter(Mandatory)][string]$Text, [Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][string]$Pattern)
    $items = @($Text -split '[,\s]+' | Where-Object { $_ -ne '' })
    if ($items.Count -eq 0) { throw "-$Name is empty" }
    foreach ($item in $items) {
        if ($item -notmatch $Pattern) { throw "-$Name has an invalid value '$item' (allowed: $Pattern)" }
    }
    return , $items
}

if (-not $SelectionSr) {
    if ($SpaceVersion -eq 5) { throw "-SpaceVersion 5 needs -SelectionSr residual or raw (ADR-078: c3 selects by residual SR)" }
    $SelectionSr = 'raw'
}
if ($SelectionRule -eq 'f1b' -and ($SpaceVersion -ne 5 -or $SelectionSr -ne 'raw')) {
    # the same rule as CampaignConfig (ADR-079): refused here, not by every silent tick
    throw "-SelectionRule f1b needs -SpaceVersion 5 and -SelectionSr raw (got $SpaceVersion / $SelectionSr)"
}
$tfList = Split-List -Text $Timeframes -Name 'Timeframes' -Pattern '^(1h|4h|1d)$'
$topList = Split-List -Text $TopM -Name 'TopM' -Pattern '^[1-9][0-9]{0,3}$'
$winList = Split-List -Text $Windows -Name 'Windows' -Pattern '^(w1|w2)$'

$user = "$env:USERDOMAIN\$env:USERNAME"
# outside the repository: a scheduled tick must not rewrite the committed measurement (copy it to docs/ to commit)
$report = Join-Path (Join-Path (Split-Path -Parent $LogDir) 'run') "campaign-$RunId.md"
$logFile = Join-Path $LogDir "campaign-$RunId.log"
$arguments = "tools\run_campaign.py --run-id $RunId --grid $Grid --space-version $SpaceVersion " +
    "--selection-sr $SelectionSr --stage1-rule $Stage1Rule --selection-rule $SelectionRule " +
    "--timeframes $($tfList -join ' ') " +
    "--top-m $($topList -join ' ') --windows $($winList -join ' ') --max-hours $MaxHours " +
    "--polars-threads $PolarsThreads --report `"$report`" --log-file `"$logFile`""
$action = New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $Project
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes $RepeatMinutes) -RepetitionDuration (New-TimeSpan -Days $Days)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Priority 7 `
    -ExecutionTimeLimit (New-TimeSpan -Hours ([Math]::Ceiling($MaxHours) + 1))
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

Write-Verbose "log: $logFile; resumable state: qr-data\run\campaign-$RunId.json"
if ($PSCmdlet.ShouldProcess($TaskName, "Register per-user scheduled task: $arguments")) {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
        -Principal $principal -Description "quant-research autonomous campaign $RunId (v2.3)" -Force |
        Select-Object TaskName, State
}
