# OPTIONAL: registers a Windows Scheduled Task that starts socialwatch when you log in,
# so collection resumes automatically after a reboot. Run only if you want that.
# Remove later with:  Unregister-ScheduledTask -TaskName socialwatch -Confirm:$false
$root = Split-Path -Parent $PSScriptRoot
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$root\scripts\run_forever.ps1`"" `
    -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "socialwatch" -Action $action -Trigger $trigger -Settings $settings `
    -Description "socialwatch continuous collection" -Force | Out-Null
Write-Host "Scheduled task 'socialwatch' registered (starts at logon)."
