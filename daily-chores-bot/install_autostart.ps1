# Registers a Windows Scheduled Task to auto-start Daily Chores Bot on user logon.
$ErrorActionPreference = "Stop"

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonExe = (Get-Command python).Source
$TaskName = "DailyChoresTelegramBot"

$Action = New-ScheduledTaskAction `
    -Execute $PythonExe `
    -Argument "-m bot.main" `
    -WorkingDirectory $ProjectDir

$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -RestartCount 5 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Description "Runs Daily Chores Telegram Bot in the background on logon." `
    -Force | Out-Null

Write-Host "Scheduled task '$TaskName' registered successfully." -ForegroundColor Green
Write-Host "To start it immediately: Start-ScheduledTask -TaskName '$TaskName'"
Write-Host "To remove it later:      Unregister-ScheduledTask -TaskName '$TaskName' -Confirm:`$false"
