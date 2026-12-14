# Home-PC driver for Aero Job Finder. Run by the scheduled task every 3 hours (see register-local-scan.ps1).
#  1. pull, 2. Workday-only scan (home IP is not throttled), 3. push data/workday_local.json,
#  4. start the GitHub Action if the last published scan is >= 170 min old.
param(
    [string]$RepoRoot = (Split-Path -Parent $PSScriptRoot),
    [int]$MinGapMinutes = 170
)

$ErrorActionPreference = 'Continue'
$logDir = Join-Path $env:LOCALAPPDATA 'aero-job-finder'
New-Item -ItemType Directory -Force $logDir | Out-Null
$log = Join-Path $logDir 'local-scan.log'

function Write-Log([string]$m) { Add-Content -Path $log -Value ("{0:yyyy-MM-dd HH:mm:ss}  {1}" -f (Get-Date), $m) }
function Limit-Log {
    try { $l = Get-Content $log -ErrorAction Stop; if ($l.Count -gt 500) { $l | Select-Object -Last 500 | Set-Content $log } } catch {}
}

# Don't run two copies at once
$mutex = New-Object System.Threading.Mutex($false, 'Global\aero-job-finder-local-scan')
if (-not $mutex.WaitOne(0)) { exit 0 }

try {
    $git = Get-ChildItem "$env:LOCALAPPDATA\GitHubDesktop\app-*\resources\app\git\cmd\git.exe" -ErrorAction SilentlyContinue |
        Sort-Object { [version]($_.FullName -replace '.*app-([\d\.]+)\\.*', '$1') } -Descending | Select-Object -First 1 -ExpandProperty FullName
    if (-not $git) { $c = Get-Command git -ErrorAction SilentlyContinue; if ($c) { $git = $c.Source } }
    if (-not $git) { Write-Log 'git.exe not found'; exit 1 }

    function Invoke-Git { param([Parameter(ValueFromRemainingArguments)]$a)
        $out = & $git @a 2>&1 | ForEach-Object { "$_" }
        $script:gitOut = ($out -join "`n").Trim()
        return $LASTEXITCODE
    }

    Set-Location $RepoRoot

    # Offline? Exit quietly.
    if ((Invoke-Git ls-remote --exit-code origin HEAD) -ne 0) { exit 0 }

    Write-Log '--- local scan start'
    if ((Invoke-Git pull --rebase --autostash) -ne 0) { Write-Log "pull failed: $gitOut"; exit 1 }

    $py = $null
    foreach ($n in 'python', 'py') { $c = Get-Command $n -ErrorAction SilentlyContinue; if ($c) { $py = $c.Source; break } }
    if (-not $py) { Write-Log 'python not found'; exit 1 }

    $out = & $py run.py --workday-only 2>&1 | ForEach-Object { "$_" }
    $rc = $LASTEXITCODE
    ($out | Select-Object -Last 15) | ForEach-Object { Write-Log "  run.py: $_" }
    if ($rc -ne 0) { Write-Log "run.py exited $rc" }

    # Commit ONLY data/workday_local.json
    $f = 'data/workday_local.json'
    Invoke-Git status --porcelain $f | Out-Null
    if ($gitOut) {
        Invoke-Git add $f | Out-Null
        if ((Invoke-Git commit -m 'Workday scan from home PC' $f) -ne 0) { Write-Log "commit failed: $gitOut" }
        else {
            $pushed = $false
            foreach ($try in 1..3) {
                if ((Invoke-Git push) -eq 0) { $pushed = $true; break }
                Write-Log "push rejected (try $try): $gitOut"
                Invoke-Git pull --rebase --autostash | Out-Null
            }
            Write-Log ("workday_local.json " + $(if ($pushed) { 'pushed' } else { 'NOT pushed' }))
        }
    } else { Write-Log 'workday_local.json unchanged' }

    # Start the Action if the last published scan is old enough
    if ((Invoke-Git fetch origin main) -eq 0 -and (Invoke-Git log -1 --format=%ct origin/main data/last_status.json) -eq 0 -and $gitOut -match '^\d+$') {
        $ageMin = ([DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - [int64]$gitOut) / 60
        $gh = (Get-Command gh -ErrorAction SilentlyContinue).Source
        if (-not $gh -and (Test-Path 'C:\Program Files\GitHub CLI\gh.exe')) { $gh = 'C:\Program Files\GitHub CLI\gh.exe' }
        if ($ageMin -lt $MinGapMinutes) { Write-Log ("last scan {0:N0} min ago: not triggering" -f $ageMin) }
        elseif (-not $gh) { Write-Log 'gh not found: cannot trigger' }
        else {
            $busy = & $gh run list -R jonasagront/aero-job-finder --workflow daily.yml --limit 5 --json status --jq '[.[] | select(.status != "completed")] | length' 2>&1 | ForEach-Object { "$_" }
            if ("$busy".Trim() -ne '0') { Write-Log "a run is already active or gh failed ($busy): not triggering" }
            else {
                $r = & $gh workflow run daily.yml -R jonasagront/aero-job-finder 2>&1 | ForEach-Object { "$_" }
                Write-Log ("last scan {0:N0} min ago: triggered Action ({1})" -f $ageMin, ($r -join ' '))
            }
        }
    } else { Write-Log "could not read last scan age: $gitOut" }
    Write-Log '--- done'
}
finally {
    Limit-Log
    $mutex.ReleaseMutex()
}

