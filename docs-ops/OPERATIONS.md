# Operations notes

README.md is partly rewritten by the bot (between marker comments), so ops docs live here.

## Scan state lives on the `scan-state` branch
`data/history.json` (~12 MB) and `data/descriptions.json` (~8 MB) are not tracked on `main` any more
(they are in `.gitignore`). Each scan:
1. restores them from branch `scan-state` (first deploy, branch absent: uses the copies still on main);
2. runs `run.py`;
3. writes them as a single fresh orphan commit and force-pushes it to `scan-state` (history never accumulates);
4. commits the rest (docs, data, README) to `main` after `git rm --cached` of the two files.

`data/jobs.json`, `last_status.json` etc. stay on main (the gate reads last_status.json's commit date).
For local previews: `powershell -File scripts\get-scan-state.ps1`.
If `scan-state` is ever deleted, restore history from an old main commit (`git show <old>:data/history.json`).

## Home-PC scan driver
`scripts\local-scan.ps1` pulls, runs `python run.py --workday-only`, pushes `data/workday_local.json`,
and starts the Action if the last scan is >= 170 min old. Log: `%LOCALAPPDATA%\aero-job-finder\local-scan.log`.
Install: `powershell -ExecutionPolicy Bypass -File scripts\register-local-scan.ps1`; remove with `unregister-local-scan.ps1`.
The workflow runs only on schedule/workflow_dispatch, so pushes from the PC never start a scan.
