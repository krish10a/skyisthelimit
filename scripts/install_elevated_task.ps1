<#
.SYNOPSIS
  Optional: Registers WinSkydive WinDriver as an elevated logon Scheduled Task
  ("WinSkydive_WinDriver_Elevated") so WinSkydive can control Admin windows
  (Task Manager, installers, elevated terminals) without UAC prompts on boot.
.NOTES
  ShellLauncher.cs continues launching user apps as normal medium-integrity.
  Run this script from an elevated (Administrator) PowerShell prompt.
#>
$ErrorActionPreference = "Stop"

$TaskName = "WinSkydive_WinDriver_Elevated"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$WinDriverExe = Join-Path $RepoRoot "win-driver\bin\Release\net9.0-windows10.0.19041.0\WinDriver.exe"

if (-not (Test-Path $WinDriverExe)) {
    throw "WinDriver.exe not found at $WinDriverExe. Build win-driver first: dotnet build win-driver/WinDriver.csproj -c Release"
}

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
    throw "Please run this script from an Administrator PowerShell prompt."
}

$Action = New-ScheduledTaskAction -Execute $WinDriverExe -WorkingDirectory (Split-Path -Parent $WinDriverExe)
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest
$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -RestartCount 2 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Principal $Principal `
    -Settings $Settings `
    -Force | Out-Null

Write-Host "Registered elevated logon task '$TaskName' -> $WinDriverExe" -ForegroundColor Green
Write-Host "To remove later, run: .\scripts\uninstall_elevated_task.ps1" -ForegroundColor Cyan
