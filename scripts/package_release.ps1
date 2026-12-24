# Reproducible Windows Release Packaging Script for WinSkydive v3.0.0
$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
$OutDir = Join-Path $RepoRoot "dist\WinSkydive-v3.0.0"

if (Test-Path $OutDir) { Remove-Item -Recurse -Force $OutDir }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null

Write-Host "[1/3] Publishing WinDriver Release..." -ForegroundColor Cyan
dotnet publish (Join-Path $RepoRoot "win-driver\WinDriver.csproj") -c Release -o (Join-Path $OutDir "win-driver") --nologo

Write-Host "[2/3] Copying browser-ext and launchers..." -ForegroundColor Cyan
Copy-Item -Recurse (Join-Path $RepoRoot "browser-ext") (Join-Path $OutDir "browser-ext")
New-Item -ItemType Directory -Force -Path (Join-Path $OutDir "scripts") | Out-Null
Copy-Item (Join-Path $RepoRoot "scripts\WinSkydive.vbs") (Join-Path $OutDir "scripts\")
Copy-Item (Join-Path $RepoRoot "scripts\launch_silent.ps1") (Join-Path $OutDir "scripts\")
Copy-Item (Join-Path $RepoRoot ".env.example") (Join-Path $OutDir ".env.example")

Write-Host "[3/3] Done: $OutDir" -ForegroundColor Green
