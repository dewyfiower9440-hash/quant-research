#Requires -Modules @{ ModuleName = 'Pester'; ModuleVersion = '5.0' }
# v2.3 step 10: the user-run task registration scripts check their arguments at registration time and, with
# -WhatIf, register nothing. Run: Invoke-Pester -Path tests/powershell -Output Detailed

BeforeAll {
    Set-StrictMode -Version Latest
    $script:Tools = Join-Path (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) 'tools'

    function Invoke-RegisterScript {
        param(
            [Parameter(Mandatory)][string]$Name,
            [string[]]$Arguments = @()
        )
        $path = Join-Path $script:Tools "$Name.ps1"
        $out = & powershell -NoProfile -NonInteractive -File $path @Arguments -WhatIf 2>&1 | Out-String
        [pscustomobject]@{ ExitCode = $LASTEXITCODE; Output = $out }
    }
}

Describe 'register_campaign_task.ps1' {
    It 'runs campaign c2 with the v3 spaces on the pre-registered grid by default' {
        $r = Invoke-RegisterScript -Name 'register_campaign_task'
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Match '--run-id c2 --grid preregistered --space-version 3'
        $r.Output | Should -Match 'Register per-user scheduled task'
    }

    It 'can still address the finished campaign c1 under its own space version' {
        $r = Invoke-RegisterScript -Name 'register_campaign_task' -Arguments @('-RunId', 'c1', '-SpaceVersion', '2')
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Match '--run-id c1 --grid preregistered --space-version 2'
    }

    It 'refuses a space version that does not exist' {
        $r = Invoke-RegisterScript -Name 'register_campaign_task' -Arguments @('-SpaceVersion', '4')
        $r.ExitCode | Should -Not -Be 0
        # the console wraps the parameter name; the set itself stays on one line (v5 since c3prep / fundfix 8-c)
        $r.Output | Should -Match 'does not belong to the set "2,3,5"'
    }

    It 'passes the selection SR and the stage-1 and selection rules, raw / r0 / funnel by default (c2 resumes)' {
        $r = Invoke-RegisterScript -Name 'register_campaign_task'
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Match '--selection-sr raw --stage1-rule r0 --selection-rule funnel'
    }

    It 'refuses the v5 spaces without an explicit selection SR (no silent raw for c3)' {
        $r = Invoke-RegisterScript -Name 'register_campaign_task' -Arguments @('-RunId', 'c3', '-SpaceVersion', '5')
        $r.ExitCode | Should -Not -Be 0
        $r.Output | Should -Match 'SelectionSr'
        $r.Output | Should -Not -Match 'Register per-user scheduled task'
    }

    It 'passes a c3 configuration on the v5 spaces' {
        $r = Invoke-RegisterScript -Name 'register_campaign_task' -Arguments @(
            '-RunId', 'c3', '-SpaceVersion', '5', '-SelectionSr', 'residual', '-Stage1Rule', 'r1', '-Universe', 'v2')
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Match '--run-id c3 --grid preregistered --space-version 5'
        $r.Output | Should -Match '--selection-sr residual --stage1-rule r1 --selection-rule funnel --universe v2 '
    }

    It 'passes the full c3 registration (c3reg) and nothing extra for c2' {
        $r = Invoke-RegisterScript -Name 'register_campaign_task' -Arguments @(
            '-Project', 'C:\dev\auto\code', '-RunId', 'c3', '-SpaceVersion', '5', '-SelectionSr', 'residual',
            '-Universe', 'v2', '-NCap', '957', '-FamilyBudget', '1.5', '-CostCalibration', 'cost-cal-v1:ecb38effb8f1',
            '-S1Calibrated', '-HarnessRecovery', '2/60')
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Match ('--selection-rule funnel --universe v2 --n-cap 957 --family-budget 1\.5 ' +
            '--cost-calibration cost-cal-v1:ecb38effb8f1 --s1-calibrated --harness-recovery 2/60 --timeframes')
        $c2 = Invoke-RegisterScript -Name 'register_campaign_task'
        $c2.Output | Should -Not -Match '--universe|--n-cap|--family-budget|--cost-calibration|--s1-calibrated|--harness'
    }

    It 'refuses the v5 spaces without an explicit universe' {
        $r = Invoke-RegisterScript -Name 'register_campaign_task' -Arguments @(
            '-RunId', 'c3', '-SpaceVersion', '5', '-SelectionSr', 'residual')
        $r.ExitCode | Should -Not -Be 0
        $r.Output | Should -Match 'Universe'
        $r.Output | Should -Not -Match 'Register per-user scheduled task'
    }

    It 'refuses c3 options that the campaign tool would refuse at every tick' {
        $base = @('-RunId', 'c3', '-SpaceVersion', '5', '-SelectionSr', 'residual', '-Universe', 'v2')
        foreach ($case in @(
                @{ Args = @('-FamilyBudget', '1.5'); Says = 'NCap' },
                @{ Args = @('-S1Calibrated'); Says = 'CostCalibration' },
                @{ Args = @('-HarnessRecovery', '61/60'); Says = 'more than it planted' },
                @{ Args = @('-HarnessRecovery', '2-60'); Says = 'HarnessRecovery' },
                @{ Args = @('-CostCalibration', 'cost-cal-v1:XYZ'); Says = 'CostCalibration' },
                @{ Args = @('-NCap', '0'); Says = 'NCap' },
                @{ Args = @('-Universe', 'v3'); Says = 'Universe' },
                @{ Args = @('-Universe', 'V2'); Says = 'Universe' },
                @{ Args = @('-CostCalibration', 'COST-CAL-V1:ECB38EFFB8F1'); Says = 'CostCalibration' })) {
            $r = Invoke-RegisterScript -Name 'register_campaign_task' -Arguments ($base + $case.Args)
            $r.ExitCode | Should -Not -Be 0
            $r.Output | Should -Match $case.Says
            $r.Output | Should -Not -Match 'Register per-user scheduled task'
        }
    }

    It 'refuses an unknown selection SR or stage-1 rule' {
        foreach ($case in @(@('-SelectionSr', 'net'), @('-Stage1Rule', 'r3'), @('-SelectionRule', 'best'))) {
            $r = Invoke-RegisterScript -Name 'register_campaign_task' -Arguments $case
            $r.ExitCode | Should -Not -Be 0
            $r.Output | Should -Not -Match 'Register per-user scheduled task'
        }
    }

    It 'refuses the f1b selection rule outside v5 with the raw SR, as the campaign tool does' {
        foreach ($case in @(
                @('-SelectionRule', 'f1b', '-SpaceVersion', '3'),
                @('-SelectionRule', 'f1b', '-SpaceVersion', '5', '-SelectionSr', 'residual'))) {
            $r = Invoke-RegisterScript -Name 'register_campaign_task' -Arguments $case
            $r.ExitCode | Should -Not -Be 0
            $r.Output | Should -Match 'f1b'
            $r.Output | Should -Not -Match 'Register per-user scheduled task'
        }
        $ok = Invoke-RegisterScript -Name 'register_campaign_task' -Arguments @(
            '-RunId', 'c3', '-SelectionRule', 'f1b', '-SpaceVersion', '5', '-SelectionSr', 'raw', '-Universe', 'v2')
        $ok.ExitCode | Should -Be 0
        $ok.Output | Should -Match '--selection-sr raw --stage1-rule r0 --selection-rule f1b'
    }

    It 'writes its report outside the repository (a tick must not rewrite a committed file)' {
        $r = Invoke-RegisterScript -Name 'register_campaign_task'
        $r.Output | Should -Match '--report "C:\\dev\\qr-data\\run\\campaign-c2\.md"'
    }

    It 'refuses an unknown grid mode before registering anything' {
        $r = Invoke-RegisterScript -Name 'register_campaign_task' -Arguments @('-Grid', 'everything')
        $r.ExitCode | Should -Not -Be 0
        $r.Output | Should -Match 'Grid'
        $r.Output | Should -Not -Match 'Register per-user scheduled task'
    }

    It 'refuses a timeframe outside 1h, 4h, 1d' {
        $r = Invoke-RegisterScript -Name 'register_campaign_task' -Arguments @('-Grid', 'cli', '-Timeframes', '1h,5m')
        $r.ExitCode | Should -Not -Be 0
        $r.Output | Should -Match "invalid value '5m'"
    }
}

Describe 'register_data_queue_task.ps1' {
    It 'runs one queue step per tick with a time budget that ends before the next tick' {
        $r = Invoke-RegisterScript -Name 'register_data_queue_task'
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Match 'run_data_queue.py --max-hours 1.75'
    }

    It 'refuses a time budget that would overlap the next tick, the boundary included' {
        foreach ($case in @(@('60', '2'), @('120', '2'))) {
            $r = Invoke-RegisterScript -Name 'register_data_queue_task' -Arguments @('-RepeatMinutes', $case[0], '-MaxHours', $case[1])
            $r.ExitCode | Should -Not -Be 0
            $r.Output | Should -Match 'must end before the next tick'
        }
    }
}

Describe 'register_validator_task.ps1' {
    It 'runs the validator with a log file' {
        $r = Invoke-RegisterScript -Name 'register_validator_task'
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Match 'run_validator.py --log-file'
    }

    It 'refuses a repeat interval under ten minutes' {
        $r = Invoke-RegisterScript -Name 'register_validator_task' -Arguments @('-RepeatMinutes', '5')
        $r.ExitCode | Should -Not -Be 0
        $r.Output | Should -Match 'ParameterArgumentValidationError'  # the parameter name may be wrapped in the output
    }
}

Describe 'register_weekly_review_task.ps1' {
    It 'runs the weekly review into a folder outside the repository with a log file' {
        $out = Join-Path $TestDrive 'vault'
        New-Item -ItemType Directory -Path $out -Force | Out-Null
        $r = Invoke-RegisterScript -Name 'register_weekly_review_task' -Arguments @(
            '-Out', $out, '-DirectionShareMin', '0.25')
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Match 'backup_research_db.py --log-file "C:\\dev\\qr-data\\logs\\research-backup\.log"; then '
        $r.Output | Should -Match 'brain_weekly_report.py --run "C:\\dev\\qr-data\\run" --out '
        $r.Output | Should -Match ('--direction-share-min 0\.25 --backups "C:\\dev\\qr-data\\backups" ' +
            '--log-file "C:\\dev\\qr-data\\logs\\weekly-review\.log"')
        $r.Output | Should -Match 'Register per-user scheduled task'
    }

    It 'trims a trailing backslash so it cannot escape the closing quote' {
        $out = Join-Path $TestDrive 'vault3'
        New-Item -ItemType Directory -Path $out -Force | Out-Null
        $r = Invoke-RegisterScript -Name 'register_weekly_review_task' -Arguments @(
            '-Out', "$out\", '-DirectionShareMin', '0.3', '-LogDir', 'C:\dev\qr-data\logs\', '-BackupDir', 'C:\dev\qr-data\backups\')
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Not -Match '\\"'
    }

    It 'refuses to register without the direction share (no default: the c3 registration fixes it)' {
        $out = Join-Path $TestDrive 'vault4'
        New-Item -ItemType Directory -Path $out -Force | Out-Null
        $r = Invoke-RegisterScript -Name 'register_weekly_review_task' -Arguments @('-Out', $out)
        $r.ExitCode | Should -Not -Be 0
        $r.Output | Should -Match 'DirectionShareMin'
        $r.Output | Should -Not -Match 'Register per-user scheduled task'
    }

    It 'refuses without the registered direction share, an output folder inside the repository, or a bad time' {
        $out = Join-Path $TestDrive 'vault2'
        New-Item -ItemType Directory -Path $out -Force | Out-Null
        $repo = Split-Path -Parent $script:Tools
        $repoDocs = Join-Path $repo 'docs'
        foreach ($case in @(
                @{ Args = @('-Project', $repo, '-Out', $repoDocs, '-DirectionShareMin', '0.3'); Says = 'outside the repository' },
                @{ Args = @('-Out', $out, '-DirectionShareMin', '1.5'); Says = 'DirectionShareMin' },
                @{ Args = @('-Out', $out, '-DirectionShareMin', '0.3', '-At', '25:00'); Says = 'At' },
                @{ Args = @('-Out', $out, '-DirectionShareMin', '0.3', '-DayOfWeek', 'Someday'); Says = 'DayOfWeek' })) {
            $r = Invoke-RegisterScript -Name 'register_weekly_review_task' -Arguments $case.Args
            $r.ExitCode | Should -Not -Be 0
            $r.Output | Should -Match $case.Says
            $r.Output | Should -Not -Match 'Register per-user scheduled task'
        }
    }
}

Describe 'register_collector_task.ps1' {
    It 'runs the collectors from the collector environment, not from the project .venv' {
        $envDir = Join-Path $TestDrive 'collector-env'
        New-Item -ItemType Directory -Path (Join-Path $envDir 'Scripts') -Force | Out-Null
        New-Item -ItemType File -Path (Join-Path $envDir 'Scripts/pythonw.exe') | Out-Null
        $r = Invoke-RegisterScript -Name 'register_collector_task' -Arguments @('-EnvDir', $envDir)
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Match 'collector interpreter: .*collector-env'
        $r.Output | Should -Not -Match '\.venv'
        $r.Output | Should -Match 'Register per-user scheduled task'
    }

    It 'refuses to register when the collector environment was not built' {
        $missing = Join-Path $TestDrive 'missing'
        $r = Invoke-RegisterScript -Name 'register_collector_task' -Arguments @('-EnvDir', $missing)
        $r.ExitCode | Should -Not -Be 0
        $r.Output | Should -Match 'build_collector_env'
        $r.Output | Should -Not -Match 'Register per-user scheduled task'
    }

    Context 'logon mode (D1)' {
        BeforeAll {
            $script:CollectorEnv = Join-Path $TestDrive 'collector-env-d1'
            New-Item -ItemType Directory -Path (Join-Path $script:CollectorEnv 'Scripts') -Force | Out-Null
            New-Item -ItemType File -Path (Join-Path $script:CollectorEnv 'Scripts/pythonw.exe') -Force | Out-Null
        }

        It 'keeps the logged-on registration by default' {
            $r = Invoke-RegisterScript -Name 'register_collector_task' -Arguments @('-EnvDir', $script:CollectorEnv)
            $r.ExitCode | Should -Be 0
            $r.Output | Should -Match 'logon mode: Interactive'
            $r.Output | Should -Not -Match 'S4U'
        }

        It 'registers an S4U task that starts at boot with -S4U, and changes nothing with -WhatIf' {
            $r = Invoke-RegisterScript -Name 'register_collector_task' -Arguments @('-EnvDir', $script:CollectorEnv, '-S4U')
            $r.ExitCode | Should -Be 0
            $r.Output | Should -Match 'logon mode: S4U: runs whether or not the user is logged on, starts at boot'
            $r.Output | Should -Match 'Register S4U scheduled task \(admin\)'
            $r.Output | Should -Match 'collector interpreter: .*collector-env-d1'
        }

        It 'puts the logged-on registration back with -Rollback' {
            $r = Invoke-RegisterScript -Name 'register_collector_task' -Arguments @('-EnvDir', $script:CollectorEnv, '-Rollback')
            $r.ExitCode | Should -Be 0
            $r.Output | Should -Match 'logon mode: rollback to Interactive'
            $r.Output | Should -Match 'Register per-user scheduled task'
        }

        It 'refuses -S4U together with -Rollback before registering anything' {
            $r = Invoke-RegisterScript -Name 'register_collector_task' -Arguments @('-EnvDir', $script:CollectorEnv, '-S4U', '-Rollback')
            $r.ExitCode | Should -Not -Be 0
            $r.Output | Should -Match 'cannot be used together'
            $r.Output | Should -Not -Match 'Register .* scheduled task'
        }

        It 'checks the collector environment before the S4U registration too' {
            $r = Invoke-RegisterScript -Name 'register_collector_task' -Arguments @('-EnvDir', (Join-Path $TestDrive 'missing'), '-S4U')
            $r.ExitCode | Should -Not -Be 0
            $r.Output | Should -Match 'build_collector_env'
        }
    }
}

Describe 'build_collector_env.ps1' {
    It 'names the environment and the lock file it would build from, and builds nothing with -WhatIf' {
        $target = Join-Path $TestDrive 'env'
        $data = Join-Path $TestDrive 'data'
        $r = Invoke-RegisterScript -Name 'build_collector_env' -Arguments @('-EnvDir', $target, '-DataRoot', $data)
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Match 'uv\.lock sha256 [0-9a-f]{64}'
        Test-Path -LiteralPath $target | Should -BeFalse
        Test-Path -LiteralPath "$target.new" | Should -BeFalse
    }

    It 'refuses a project folder without a lock file' {
        $data = Join-Path $TestDrive 'data'
        $r = Invoke-RegisterScript -Name 'build_collector_env' -Arguments @('-Project', "$TestDrive", '-DataRoot', $data)
        $r.ExitCode | Should -Not -Be 0
        $r.Output | Should -Match 'Project'  # refused by the parameter check, not by a running collector
        $r.Output | Should -Not -Match 'collectors are running'
    }
}

Describe 'register_d0_task.ps1' {
    BeforeAll {
        $script:D0Env = Join-Path $TestDrive 'd0-env'
        New-Item -ItemType Directory -Path (Join-Path $script:D0Env 'Scripts') -Force | Out-Null
        New-Item -ItemType File -Path (Join-Path $script:D0Env 'Scripts/python.exe') | Out-Null
        $script:OldD0 = Join-Path $TestDrive 'code-d0'
        New-Item -ItemType Directory -Path (Join-Path $script:OldD0 '.venv/Scripts') -Force | Out-Null
        New-Item -ItemType File -Path (Join-Path $script:OldD0 '.venv/Scripts/python.exe') | Out-Null
    }

    It 'runs the six jobs of the repository package from the D0 environment, and changes nothing with -WhatIf' {
        $r = Invoke-RegisterScript -Name 'register_d0_task' -Arguments @('-EnvDir', $script:D0Env)
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Match 'd0 interpreter: .*d0-env.*python\.exe'
        $r.Output | Should -Not -Match '\.venv'
        foreach ($job in '1m', '1h', '1d', 'upbit-sec', 'ext', 'binance-contract-ls') {
            $r.Output | Should -Match "qr-d0-${job}: -m quant_research\.d0\.cli --once $job"
        }
        ([regex]::Matches($r.Output, 'Register scheduled task')).Count | Should -Be 6
        # data expansion 2: ext runs the bithumb-wallet job, so a task of the old name is never registered again
        $r.Output | Should -Match 'retired \(replaced by qr-d0-ext; disabled if present, not registered again\): qr-d0-bithumb-wallet'
        $r.Output | Should -Not -Match 'qr-d0-bithumb-wallet: -m'
    }

    It 'starts the two data expansion jobs at hh:22:15 and hh:37:15, hourly' {
        $text = Get-Content -LiteralPath (Join-Path $script:Tools 'register_d0_task.ps1') -Raw
        $text | Should -Match "'ext'\s+Trigger = New-ScheduledTaskTrigger -Once -At '00:22:15' -RepetitionInterval \(New-TimeSpan -Hours 1\)"
        $text | Should -Match "binance-contract-ls'\s+Trigger = New-ScheduledTaskTrigger -Once -At '00:37:15' -RepetitionInterval \(New-TimeSpan -Hours 1\)"
    }

    It 'defaults to an environment of its own, neither the project .venv nor the T0 collector environment' {
        $text = Get-Content -LiteralPath (Join-Path $script:Tools 'register_d0_task.ps1') -Raw
        $text.Contains('$EnvDir = ''C:\dev\qr-d0-env''') | Should -BeTrue
        $text | Should -Not -Match 'qr-collector-env'
    }

    It 'refuses to register when the D0 environment was not built' {
        $r = Invoke-RegisterScript -Name 'register_d0_task' -Arguments @('-EnvDir', (Join-Path $TestDrive 'missing'))
        $r.ExitCode | Should -Not -Be 0
        $r.Output | Should -Match 'python\.exe not found'
        $r.Output | Should -Match 'd0\.md'
        $r.Output | Should -Not -Match 'Register scheduled task'
        $r.Output | Should -Not -Match 'Disable scheduled task'
    }

    It 'warns, and still goes on, when the environment does not name the commit it was installed from' {
        $r = Invoke-RegisterScript -Name 'register_d0_task' -Arguments @('-EnvDir', $script:D0Env)
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Match '_build_sha\.txt'
        $r.Output | Should -Match 'git_sha\s+null'  # the console wraps the warning line
        ([regex]::Matches($r.Output, 'Register scheduled task')).Count | Should -Be 6
    }

    It 'names the installed commit when the environment has its build file' {
        $envDir = Join-Path $TestDrive 'd0-env-built'
        New-Item -ItemType Directory -Path (Join-Path $envDir 'Scripts') -Force | Out-Null
        New-Item -ItemType File -Path (Join-Path $envDir 'Scripts/python.exe') | Out-Null
        $sha = '0123456789abcdef0123456789abcdef01234567'
        [System.IO.File]::WriteAllText((Join-Path $envDir '_build_sha.txt'), "$sha`n", [System.Text.UTF8Encoding]::new($false))
        $r = Invoke-RegisterScript -Name 'register_d0_task' -Arguments @('-EnvDir', $envDir)
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Match "d0 build: $sha"
        $r.Output | Should -Not -Match 'git_sha\s+null'
    }

    # The collector (store.build_sha, tests/d0/test_root_guard.py) reads the same files the same way.
    It 'reads the commit from a build file written <Name>' -ForEach @(
        @{ Name = 'with a UTF-8 byte order mark'; Encoding = [System.Text.UTF8Encoding]::new($true); Text = "0123456789abcdef0123456789abcdef01234567`r`n" }
        @{ Name = 'in upper case with white space around it'; Encoding = [System.Text.UTF8Encoding]::new($false); Text = "  0123456789ABCDEF0123456789ABCDEF01234567 `r`n`r`n" }
    ) {
        $envDir = Join-Path $TestDrive "d0-env-ok-$($Name -replace '[^a-zA-Z0-9]', '-')"
        New-Item -ItemType Directory -Path (Join-Path $envDir 'Scripts') -Force | Out-Null
        New-Item -ItemType File -Path (Join-Path $envDir 'Scripts/python.exe') | Out-Null
        [System.IO.File]::WriteAllText((Join-Path $envDir '_build_sha.txt'), $Text, $Encoding)
        $r = Invoke-RegisterScript -Name 'register_d0_task' -Arguments @('-EnvDir', $envDir)
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Match 'd0 build: 0123456789abcdef0123456789abcdef01234567'
        $r.Output | Should -Not -Match 'does\s+not\s+hold\s+a\s+commit'
    }

    It 'warns, and still goes on, when the build file is <Name>' -ForEach @(
        @{ Name = 'UTF-16 (the 5.1 redirect)'; Encoding = [System.Text.UnicodeEncoding]::new($false, $true); Content = "0123456789abcdef0123456789abcdef01234567`r`n" }
        @{ Name = 'two lines'; Encoding = [System.Text.UTF8Encoding]::new($false); Content = "0123456789abcdef0123456789abcdef01234567`n89abcdef0123456789abcdef0123456789abcdef`n" }
        @{ Name = 'not UTF-8'; Encoding = [System.Text.Encoding]::GetEncoding(28591); Content = "0123456789abcdef0123456789abcdef0123456$([char]0xFF)" }
    ) {
        $envDir = Join-Path $TestDrive "d0-env-bad-$($Name -replace '[^a-zA-Z0-9]', '-')"
        New-Item -ItemType Directory -Path (Join-Path $envDir 'Scripts') -Force | Out-Null
        New-Item -ItemType File -Path (Join-Path $envDir 'Scripts/python.exe') | Out-Null
        [System.IO.File]::WriteAllText((Join-Path $envDir '_build_sha.txt'), $Content, $Encoding)
        $r = Invoke-RegisterScript -Name 'register_d0_task' -Arguments @('-EnvDir', $envDir)
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Match 'does\s+not\s+hold\s+a\s+commit'  # the console wraps the warning line
        $r.Output | Should -Not -Match 'd0 build:'
        ([regex]::Matches($r.Output, 'Register scheduled task')).Count | Should -Be 6
    }

    It 'warns, and still goes on, when the build file is <Name>' -ForEach @(
        @{ Name = 'empty'; Content = '' }
        @{ Name = 'a blank line'; Content = "`n" }
        @{ Name = 'not a commit id'; Content = "main`n" }
        @{ Name = 'too short'; Content = "0123456789abcdef`n" }
    ) {
        $envDir = Join-Path $TestDrive "d0-env-$($Name -replace ' ', '-')"
        New-Item -ItemType Directory -Path (Join-Path $envDir 'Scripts') -Force | Out-Null
        New-Item -ItemType File -Path (Join-Path $envDir 'Scripts/python.exe') | Out-Null
        [System.IO.File]::WriteAllText((Join-Path $envDir '_build_sha.txt'), $Content, [System.Text.UTF8Encoding]::new($false))
        $r = Invoke-RegisterScript -Name 'register_d0_task' -Arguments @('-EnvDir', $envDir)
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Match 'does\s+not\s+hold\s+a\s+commit'  # the console wraps the warning line
        $r.Output | Should -Not -Match 'd0 build:'
        ([regex]::Matches($r.Output, 'Register scheduled task')).Count | Should -Be 6
    }

    It 'can put the tasks back on the collector outside the repository' {
        $r = Invoke-RegisterScript -Name 'register_d0_task' -Arguments @('-Rollback', '-OldProject', $script:OldD0)
        $r.ExitCode | Should -Be 0
        $r.Output | Should -Match 'd0 interpreter: .*code-d0.*\.venv.*python\.exe'
        foreach ($job in '1m', '1h', '1d', 'upbit-sec') {
            $r.Output | Should -Match "qr-d0-${job}: -m d0\.cli --once $job"
        }
        $r.Output | Should -Not -Match 'quant_research'
        # the old collector has no data expansion jobs: their tasks are disabled with the others, never registered
        $r.Output | Should -Match 'left disabled \(no such job outside the repository\): qr-d0-ext, qr-d0-binance-contract-ls'
        $r.Output | Should -Not -Match 'qr-d0-ext: -m'
        $r.Output | Should -Not -Match 'qr-d0-bithumb-wallet: -m'
        ([regex]::Matches($r.Output, 'Register scheduled task')).Count | Should -Be 4
    }

    It 'says which tasks are left disabled when a registration fails half way' {
        # In process with every task cmdlet mocked, and under a prefix no live task has: nothing real is touched.
        $prefix = 'zz-d0test'
        Mock Get-ScheduledTask {
            foreach ($job in '1m', '1h', '1d', 'upbit-sec') {
                [pscustomobject]@{ TaskName = "zz-d0test-$job"; State = 'Ready' }
            }
        }
        Mock Disable-ScheduledTask { }
        Mock Register-ScheduledTask { }  # the first task registers
        Mock Register-ScheduledTask { throw 'Access is denied.' } -ParameterFilter { $TaskName -ne 'zz-d0test-1m' }
        $path = Join-Path $script:Tools 'register_d0_task.ps1'
        $failure = $null
        try {
            & $path -EnvDir $script:D0Env -TaskPrefix $prefix -WaitSeconds 0 3>$null | Out-Null
        } catch {
            $failure = "$_"
        }
        $failure | Should -Not -BeNullOrEmpty
        $failure | Should -Match 'registering failed: Access is denied\.'
        $failure | Should -Match 'Registered and enabled with the new definition: zz-d0test-1m\.'
        $failure | Should -Match 'still DISABLED: zz-d0test-1h, zz-d0test-1d, zz-d0test-upbit-sec, zz-d0test-ext, zz-d0test-binance-contract-ls\.'
        $failure | Should -Match 'Get-ScheduledTask zz-d0test-\* \| Enable-ScheduledTask'
        Should -Invoke Disable-ScheduledTask -Times 4 -Exactly
        Should -Invoke Register-ScheduledTask -Times 2 -Exactly
    }

    It 'shows the state of the six tasks after a full registration' {
        Mock Get-ScheduledTask {
            foreach ($job in '1m', '1h', '1d', 'upbit-sec', 'bithumb-wallet', 'ext', 'binance-contract-ls') {
                [pscustomobject]@{ TaskName = "zz-d0test-$job"; State = 'Ready' }
            }
        }
        Mock Disable-ScheduledTask { }
        Mock Register-ScheduledTask { }
        $path = Join-Path $script:Tools 'register_d0_task.ps1'
        $out = & $path -EnvDir $script:D0Env -TaskPrefix 'zz-d0test' -WaitSeconds 0 3>$null
        $states = @($out | Where-Object { $_ -isnot [string] })
        $states.Count | Should -Be 6
        # the retired bithumb-wallet task is disabled, not shown among the six registered ones
        ($states | ForEach-Object { $_.TaskName }) -join ',' | Should -Be 'zz-d0test-1m,zz-d0test-1h,zz-d0test-1d,zz-d0test-upbit-sec,zz-d0test-ext,zz-d0test-binance-contract-ls'
        Should -Invoke Disable-ScheduledTask -ParameterFilter { $TaskName -eq 'zz-d0test-bithumb-wallet' } -Times 1 -Exactly
        Should -Invoke Register-ScheduledTask -ParameterFilter { $TaskName -eq 'zz-d0test-bithumb-wallet' } -Times 0 -Exactly
        Should -Invoke Register-ScheduledTask -Times 6 -Exactly
    }

    It 'disables before it registers and never kills a running instance' {
        $text = Get-Content -LiteralPath (Join-Path $script:Tools 'register_d0_task.ps1') -Raw
        $disable = $text.IndexOf('Disable-ScheduledTask -TaskName')
        $disable | Should -BeGreaterThan 0
        $disable | Should -BeLessThan $text.IndexOf('Register-ScheduledTask -TaskName')
        $text | Should -Not -Match 'Stop-ScheduledTask|Stop-Process'
    }
}
