<#
.SYNOPSIS
  Removes the optional elevated WinSkydive logon Scheduled Task.
#>
$ErrorActionPreference = "Stop"

$TaskName = "WinSkydive_WinDriver_Elevated"
$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed scheduled task '$TaskName'." -ForegroundColor Green
} else {
    Write-Host "Scheduled task '$TaskName' is not registered." -ForegroundColor Yellow
}
