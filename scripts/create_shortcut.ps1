param(
    [switch]$AddToStartup
)
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$VbsPath = Join-Path $RepoRoot "scripts\WinSkydive.vbs"
$ReleaseExe = Join-Path $RepoRoot "win-driver\bin\Release\net9.0-windows10.0.19041.0\WinDriver.exe"
$IconPath = if (Test-Path $ReleaseExe) { "$ReleaseExe,0" } else { "shell32.dll,24" }

$WshShell = New-Object -ComObject WScript.Shell

function New-WinSkydiveShortcut([string]$LinkPath) {
    $sc = $WshShell.CreateShortcut($LinkPath)
    $sc.TargetPath = "wscript.exe"
    $sc.Arguments = "`"$VbsPath`""
    $sc.WorkingDirectory = $RepoRoot
    $sc.Description = "Launch WinSkydive (windowless)"
    $sc.IconLocation = $IconPath
    $sc.Save()
    Write-Host "Created shortcut: $LinkPath" -ForegroundColor Green
}

$DesktopLink = Join-Path ([Environment]::GetFolderPath("Desktop")) "WinSkydive.lnk"
New-WinSkydiveShortcut $DesktopLink

if ($AddToStartup) {
    $StartupLink = Join-Path ([Environment]::GetFolderPath("Startup")) "WinSkydive.lnk"
    New-WinSkydiveShortcut $StartupLink
}
