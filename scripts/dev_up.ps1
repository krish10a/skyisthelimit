$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$WinDriverProj = Join-Path $RepoRoot "win-driver\WinDriver.csproj"
$ReleaseExe = Join-Path $RepoRoot "win-driver\bin\Release\net9.0-windows10.0.19041.0\WinDriver.exe"
$DebugExe = Join-Path $RepoRoot "win-driver\bin\Debug\net9.0-windows10.0.19041.0\WinDriver.exe"
$PythonExe = Join-Path $RepoRoot "agent-core\.venv\Scripts\python.exe"
$CliPy = Join-Path $RepoRoot "agent-core\cli.py"
$EnvFile = Join-Path $RepoRoot ".env"
$ModelsDir = Join-Path $env:LOCALAPPDATA "WinSkydive\models"

if (Test-Path $ReleaseExe) {
    $WinDriverExe = $ReleaseExe
    $BuildFlavor = "Release"
} elseif (Test-Path $DebugExe) {
    $WinDriverExe = $DebugExe
    $BuildFlavor = "Debug"
} else {
    Write-Host "[dev_up] No WinDriver binary found; building Release..." -ForegroundColor Cyan
    dotnet build $WinDriverProj -c Release
    if ($LASTEXITCODE -ne 0) { throw "WinDriver Release build failed." }
    $WinDriverExe = $ReleaseExe
    $BuildFlavor = "Release"
}

if (-not (Test-Path $PythonExe)) {
    throw "Missing venv at $PythonExe. Run: uv venv agent-core/.venv && uv pip install --python agent-core/.venv/Scripts/python.exe -r agent-core/requirements.txt"
}

# Preflight banner
$hasKey = $false
if (Test-Path $EnvFile) {
    $envContent = Get-Content $EnvFile -Raw
    if ($envContent -match "GEMINI_API_KEY=(?!\s*$|\s*your[_-])\S+") {
        $hasKey = $true
    }
}

$vadOk = Test-Path (Join-Path $ModelsDir "silero_vad.onnx")
$asrOk = Test-Path (Join-Path $ModelsDir "sherpa-onnx-moonshine-tiny-en-int8\tokens.txt")
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)

Write-Host "================================================================" -ForegroundColor DarkCyan
Write-Host " WinSkydive v1.0 Launcher" -ForegroundColor Cyan
Write-Host "  WinDriver : $BuildFlavor ($(if ($isAdmin) { 'Elevated' } else { 'Standard' }))"
Write-Host "  .env Key  : $(if ($hasKey) { 'OK (GEMINI_API_KEY set)' } else { 'MISSING (set in .env for Gear 1/2)' })" -ForegroundColor $(if ($hasKey) { 'Green' } else { 'Yellow' })
Write-Host "  Voice CPU : $(if ($vadOk -and $asrOk) { 'Ready (Silero VAD + Moonshine Tiny)' } else { 'Missing (run scripts/download_voice_models.py)' })" -ForegroundColor $(if ($vadOk -and $asrOk) { 'Green' } else { 'Yellow' })
Write-Host "  Hotkeys   : Ctrl+Space (Pill) | Ctrl+Shift+Space (Voice) | Esc / 2xEsc (Abort)"
Write-Host "================================================================" -ForegroundColor DarkCyan

$wdProc = Start-Process -FilePath $WinDriverExe -PassThru
try {
    $ready = $false
    for ($i = 0; $i -lt 50; $i++) {
        try {
            $tcp = New-Object System.Net.Sockets.TcpClient
            $tcp.Connect("127.0.0.1", 18789)
            $tcp.Close()
            $ready = $true
            break
        } catch {
            Start-Sleep -Milliseconds 150
        }
    }
    if (-not $ready) {
        Write-Warning "[dev_up] WinDriver did not open :18789 in time; continuing anyway."
    }

    & $PythonExe $CliPy
}
finally {
    if ($wdProc -and -not $wdProc.HasExited) {
        Write-Host "[dev_up] Stopping WinDriver..." -ForegroundColor Cyan
        Stop-Process -Id $wdProc.Id -Force -ErrorAction SilentlyContinue
    }
}
