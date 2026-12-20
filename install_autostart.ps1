# Starts the bot automatically (hidden) when you log in to Windows.
$ErrorActionPreference = "Stop"

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Python = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
if (-not $Python) { $Python = (Get-Command python).Source }
$TaskName = "DailyTasksTelegramBot"

Unregister-ScheduledTask -TaskName "DailyChoresTelegramBot" -Confirm:$false -ErrorAction SilentlyContinue

$Action = New-ScheduledTaskAction -Execute $Python -Argument "-m bot" -WorkingDirectory $ProjectDir
$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -RestartCount 99 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero)

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings `
    -Description "Daily Tasks Telegram Bot" -Force | Out-Null

Write-Host "Registered '$TaskName'. Start now: Start-ScheduledTask -TaskName '$TaskName'" -ForegroundColor Green
Write-Host "Remove: Unregister-ScheduledTask -TaskName '$TaskName' -Confirm:`$false"
