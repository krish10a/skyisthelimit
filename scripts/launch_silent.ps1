$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$ReleaseExe = Join-Path $RepoRoot "win-driver\bin\Release\net9.0-windows10.0.19041.0\WinDriver.exe"
$DebugExe = Join-Path $RepoRoot "win-driver\bin\Debug\net9.0-windows10.0.19041.0\WinDriver.exe"
$WinDriverExe = if (Test-Path $ReleaseExe) { $ReleaseExe } else { $DebugExe }
$PythonwExe = Join-Path $RepoRoot "agent-core\.venv\Scripts\pythonw.exe"
$DaemonPy = Join-Path $RepoRoot "agent-core\daemon.py"
$LogDir = Join-Path $env:LOCALAPPDATA "WinSkydive\logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$BootLog = Join-Path $LogDir "daemon_boot.log"

function Test-PortOpen([int]$Port) {
    try {
        $tcp = New-Object System.Net.Sockets.TcpClient
        $tcp.Connect("127.0.0.1", $Port)
        $tcp.Close()
        return $true
    } catch {
        return $false
    }
}

# Start WinDriver if not already listening on :18789
if (-not (Test-PortOpen 18789)) {
    if (-not (Test-Path $WinDriverExe)) {
        "[$(Get-Date -Format o)] Missing WinDriver.exe: $WinDriverExe" | Add-Content -Path $BootLog
        exit 1
    }
    Start-Process -FilePath $WinDriverExe -WorkingDirectory (Split-Path -Parent $WinDriverExe) | Out-Null
    for ($i = 0; $i -lt 50; $i++) {
        if (Test-PortOpen 18789) { break }
        Start-Sleep -Milliseconds 150
    }
}

# Start windowless daemon.py if not already listening on :18790
if (-not (Test-PortOpen 18790)) {
    if (-not (Test-Path $PythonwExe)) {
        "[$(Get-Date -Format o)] Missing pythonw.exe: $PythonwExe" | Add-Content -Path $BootLog
        exit 2
    }
    Start-Process -FilePath $PythonwExe -ArgumentList "`"$DaemonPy`"" -WorkingDirectory $RepoRoot -WindowStyle Hidden | Out-Null
}
