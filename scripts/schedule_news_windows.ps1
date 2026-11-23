# Registers a daily Windows scheduled task that sends the economic news digest to Telegram.
# Runs as you, only while you are signed in; if the computer was off at the scheduled time,
# it runs as soon as possible afterwards. Remove it with:
#   Unregister-ScheduledTask -TaskName "Economic news digest" -Confirm:$false
param(
    [string]$Time = "08:00"
)
$ErrorActionPreference = "Stop"
$project = Split-Path -Parent $PSScriptRoot
$python = (Get-Command python).Source
$action = New-ScheduledTaskAction -Execute $python -Argument "-m app.newsbot send" -WorkingDirectory $project
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
Register-ScheduledTask -TaskName "Economic news digest" -Action $action -Trigger $trigger -Settings $settings `
    -Description "Top 10 economic news to Telegram (python -m app.newsbot send)" -Force | Out-Null
Write-Output "Scheduled daily at $Time using $python in $project"
