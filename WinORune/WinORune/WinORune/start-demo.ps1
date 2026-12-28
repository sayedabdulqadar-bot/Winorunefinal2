# ============================================================================
# WinORune — Demo Launcher (Windows PowerShell)
# ============================================================================
# Usage:
#   1) cp .env.example .env  and fill in: SQL URL, AI key, Slack, PagerDuty
#   2) .\start-demo.ps1
#
# Starts: backend (FastAPI :8000) + error-trigger-app control room (:4100)
# Prints: connection checklist + demo flow.
# ============================================================================

param(
    [switch]$SkipBackend,
    [switch]$SkipTriggerApp
)

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

if (Test-Path ".env") {
    Write-Host "Loading .env ..." -ForegroundColor DarkGray
    Get-Content ".env" | ForEach-Object {
        if ($_ -match "^\s*([^#=]+)=(.*)$") {
            $name = $Matches[1].Trim()
            $val = $Matches[2].Trim()
            [Environment]::SetEnvironmentVariable($name, $val, "Process")
        }
    }
}

Write-Host ""
Write-Host "================ WinORune Demo Launcher ================" -ForegroundColor Cyan
Write-Host ""

$missing = @()
if (-not $env:POSTGRES_URL -and -not $env:DATABASE_URL -and -not $env:NEON_DATABASE_URL) {
    $missing += "Postgres URL (POSTGRES_URL / DATABASE_URL / NEON_DATABASE_URL)"
}
if (-not $env:GEMINI_API_KEY -and -not $env:ANTHROPIC_API_KEY -and -not $env:OPENROUTER_API_KEY -and $env:USE_LITELLM -ne "true") {
    $missing += "AI key (GEMINI_API_KEY / ANTHROPIC_API_KEY / etc)"
}
if ($env:SLACK_ENABLED -eq "true" -and -not $env:SLACK_WEBHOOK_URL) {
    $missing += "Slack webhook (SLACK_WEBHOOK_URL)"
}
if ($env:PAGERDUTY_ENABLED -eq "true" -and -not $env:PAGERDUTY_EVENTS_INTEGRATION_KEY) {
    $missing += "PagerDuty events key (PAGERDUTY_EVENTS_INTEGRATION_KEY)"
}
if (-not $env:WINORUNE_CLIENT_INGEST_KEY) {
    $missing += "Client ingest key (WINORUNE_CLIENT_INGEST_KEY)"
}
if ($env:TELEGRAM_ENABLED -eq "true" -and (-not $env:TELEGRAM_BOT_TOKEN -or -not $env:TELEGRAM_CHAT_ID)) {
    $missing += "Telegram (TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID) - check GET /api/v1/telegram/status"
}

if ($missing.Count -gt 0) {
    Write-Host "Missing configuration (app will still run; fixing these makes the demo complete):" -ForegroundColor Yellow
    $missing | ForEach-Object { Write-Host "  - $_" -ForegroundColor Yellow }
    Write-Host ""
} else {
    Write-Host "All required configuration present." -ForegroundColor Green
}
Write-Host ("AI mode   : " + $(if ($env:AI_MODE) { $env:AI_MODE } else { "yolo (default)" }))
Write-Host ("Slack     : " + $(if ($env:SLACK_ENABLED -eq "true") { "enabled" } else { "disabled" }))
Write-Host ("PagerDuty : " + $(if ($env:PAGERDUTY_ENABLED -eq "true") { "enabled" } else { "disabled" }))
Write-Host ("Telegram  : " + $(if ($env:TELEGRAM_ENABLED -eq "true" -and $env:TELEGRAM_BOT_TOKEN -and $env:TELEGRAM_CHAT_ID) { "enabled" } elseif ($env:TELEGRAM_ENABLED -eq "true") { "enabled but NOT configured (see /api/v1/telegram/status)" } else { "disabled" }))
Write-Host ""

$jobs = @()

if (-not $SkipBackend) {
    Write-Host "Starting WinORune backend on http://localhost:8000 ..." -ForegroundColor Green
    Push-Location "backend"
    # Prefer the project venv (backend\.venv); fall back to a legacy ..\..\venv
    # then to whatever `python` is on PATH.
    $python = ".\.venv\Scripts\python.exe"
    if (-not (Test-Path $python)) { $python = "..\..\venv\Scripts\python.exe" }
    if (-not (Test-Path $python)) { $python = "python" }
    $jobs += Start-Process -FilePath $python -ArgumentList "-m","uvicorn","api_server:app","--host","0.0.0.0","--port","8000" -PassThru -WindowStyle Hidden
    Pop-Location
}

if (-not $SkipTriggerApp) {
    Write-Host "Starting Error Control Room on http://localhost:4100 ..." -ForegroundColor Green
    Push-Location "error-trigger-app"
    $npxNode = "node"
    $jobs += Start-Process -FilePath $npxNode -ArgumentList "src/server.js" -PassThru -WindowStyle Hidden
    Pop-Location
}

Write-Host ""
Write-Host "================ Demo endpoints ================" -ForegroundColor Cyan
Write-Host "  Backend API      : http://localhost:8000/health"
Write-Host "  Trigger app      : http://localhost:4100"
Write-Host "  Error buttons    : http://localhost:4100  (click a card -> incident -> AI -> YOLO resolve)"
Write-Host "  Frontend         : http://localhost:3000  (start manually: cd frontend && npm run dev)"
Write-Host ""
Write-Host "To stop: close these windows or run:  Stop-Process -Id $($jobs.Id -join ',') " -ForegroundColor DarkGray
Write-Host "=================================================" -ForegroundColor Cyan