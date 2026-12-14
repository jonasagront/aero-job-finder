# Pull the scan-state files (history.json, descriptions.json) from the scan-state branch into data/.
# Run this once before a local preview / local run.py. Nothing is staged or committed.
param([string]$RepoRoot = (Split-Path -Parent $PSScriptRoot))

$ErrorActionPreference = 'Continue'
$git = Get-ChildItem "$env:LOCALAPPDATA\GitHubDesktop\app-*\resources\app\git\cmd\git.exe" -ErrorAction SilentlyContinue |
    Sort-Object { [version]($_.FullName -replace '.*app-([\d\.]+)\\.*', '$1') } -Descending | Select-Object -First 1 -ExpandProperty FullName
if (-not $git) { $c = Get-Command git -ErrorAction SilentlyContinue; if ($c) { $git = $c.Source } }
if (-not $git) { throw 'git.exe not found' }

Set-Location $RepoRoot
& $git fetch --depth=1 origin scan-state
if ($LASTEXITCODE -ne 0) { Write-Host 'No scan-state branch (or offline). Files on main, if any, are already in data/.'; exit 1 }
& $git restore --source=FETCH_HEAD --worktree -- data/history.json data/descriptions.json
if ($LASTEXITCODE -ne 0) { throw 'restore failed' }
Get-ChildItem data\history.json, data\descriptions.json | Select-Object Name, Length, LastWriteTime
