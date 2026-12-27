param([switch]$Uninstall,[string]$MorningWakeTime)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\pythonw.exe"
if (-not (Test-Path $python)) { $python = (Get-Command pythonw.exe -ErrorAction Stop).Source }
if ($Uninstall) {
    foreach ($name in @("JarvisWatchdog","JarvisMorningWake")) {
        if (Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue) { Unregister-ScheduledTask -TaskName $name -Confirm:$false }
    }
    return
}
$action = New-ScheduledTaskAction -Execute $python -Argument "-m jarvis watchdog --no-voice" -WorkingDirectory $root
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "JarvisWatchdog" -Action $action -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME) -Settings $settings -User $env:USERNAME -RunLevel Limited -Force
if ($MorningWakeTime) {
    $wake = [DateTime]::ParseExact($MorningWakeTime,"HH:mm",[Globalization.CultureInfo]::InvariantCulture)
    $wakeSettings = New-ScheduledTaskSettingsSet -WakeToRun -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
    Register-ScheduledTask -TaskName "JarvisMorningWake" -Action $action -Trigger (New-ScheduledTaskTrigger -Daily -At $wake) -Settings $wakeSettings -User $env:USERNAME -RunLevel Limited -Force
}
