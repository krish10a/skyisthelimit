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

# Clean up any stale/orphaned WinDriver.exe or daemon.py instances so launch always succeeds cleanly.
Get-Process -Name "WinDriver" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match "agent-core\\daemon\.py" } | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Milliseconds 250

if (-not (Test-Path $WinDriverExe)) {
    "[$(Get-Date -Format o)] Missing WinDriver.exe: $WinDriverExe" | Add-Content -Path $BootLog
    exit 1
}

$wdProc = Start-Process -FilePath $WinDriverExe -WorkingDirectory (Split-Path -Parent $WinDriverExe) -PassThru
for ($i = 0; $i -lt 50; $i++) {
    if (Test-PortOpen 18789) { break }
    Start-Sleep -Milliseconds 150
}

if (-not (Test-Path $PythonwExe)) {
    "[$(Get-Date -Format o)] Missing pythonw.exe: $PythonwExe" | Add-Content -Path $BootLog
    exit 2
}

Start-Process -FilePath $PythonwExe -ArgumentList "`"$DaemonPy`" --parent-pid $($wdProc.Id)" -WorkingDirectory $RepoRoot -WindowStyle Hidden | Out-Null
