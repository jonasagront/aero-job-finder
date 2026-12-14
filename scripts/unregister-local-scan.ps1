# Removes the "Aero Job Finder - home scan" scheduled task.
Unregister-ScheduledTask -TaskName 'Aero Job Finder - home scan' -Confirm:$false -ErrorAction SilentlyContinue
Write-Host 'Removed (if it existed).'
