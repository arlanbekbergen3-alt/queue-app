param(
    [int]$Port = 8000,
    [switch]$EngineeringDemo,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
Set-Location $Root
$Base = "http://127.0.0.1:$Port"
$WebhookSecret = "demo-webhook-secret-0123456789"

function Write-Step([string]$Text) { Write-Host "== $Text" -ForegroundColor Cyan }
function Stop-WithError([string]$Text) { Write-Host $Text -ForegroundColor Red; exit 1 }

$python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

$envFile = Join-Path $Root ".env"
if (-not (Test-Path $envFile)) { Stop-WithError "Нет файла .env в $Root" }
$line = Get-Content $envFile -Encoding UTF8 | Where-Object { $_ -match '^\s*DB_PASSWORD\s*=' } | Select-Object -First 1
if (-not $line) { Stop-WithError "В .env нет DB_PASSWORD" }
$password = ($line -replace '^\s*DB_PASSWORD\s*=\s*', '').Trim().Trim('"').Trim("'")
$env:DATABASE_URL = "postgresql+asyncpg://postgres:" + [Uri]::EscapeDataString($password) + "@localhost:5434/queue_demo"
$env:PAYMENT_WEBHOOK_SECRET = $WebhookSecret

if ($EngineeringDemo) {
    $env:API_BASE_URL = $Base
    Write-Step "Инженерное демо против $Base (база queue_demo)"
    & $python -m db.demo.engineering_demo
    exit $LASTEXITCODE
}

Write-Step "Docker и база queue_db (порт 5434)"
docker info *> $null
if ($LASTEXITCODE -ne 0) { Stop-WithError "Docker не отвечает: запустите Docker Desktop и повторите." }
docker compose up -d postgres
if ($LASTEXITCODE -ne 0) { Stop-WithError "Не удалось запустить контейнер базы (docker compose up -d postgres)." }
$health = ""
for ($i = 0; $i -lt 30; $i++) {
    $health = docker inspect -f "{{.State.Health.Status}}" queue_db
    if ($health -eq "healthy") { break }
    Start-Sleep -Seconds 2
}
if ($health -ne "healthy") { Stop-WithError "База не стала healthy за минуту: docker logs queue_db" }
$demo = docker exec queue_db psql -U postgres -Atc "SELECT 1 FROM pg_database WHERE datname = 'queue_demo'"
if ($demo -ne "1") { Stop-WithError "Нет базы queue_demo: подготовьте её по db/demo/README.md, раздел «Подготовка»." }

Write-Step "Порт $Port"
$busy = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($busy) {
    $api = docker ps --filter "name=queue_api" --filter "status=running" -q
    if ($api -and $Port -eq 8000) {
        Stop-WithError "Порт 8000 занят контейнером queue_api (он работает на queue_db). Остановите его: docker compose stop web, или запустите на другом порту: .\db\demo\start_demo.ps1 -Port 8001"
    }
    Stop-WithError "Порт $Port занят. Запустите на другом: .\db\demo\start_demo.ps1 -Port $($Port + 1)"
}

$env:PAYMENT_ENABLED = "true"
$env:PAYMENT_MOCK_ENABLED = "true"
$env:PAYMENT_PROVIDER_API_KEY = "demo-provider-key-0123456789"
$env:PAYMENT_PROVIDER_URL = "$Base/mock-provider"
$env:PUBLIC_BASE_URL = $Base

if (-not $NoBrowser) {
    Start-Job -ArgumentList $Base -ScriptBlock {
        param($u)
        for ($i = 0; $i -lt 60; $i++) {
            try {
                Invoke-WebRequest "$u/health" -UseBasicParsing -TimeoutSec 2 | Out-Null
                Start-Process "$u/teacher"
                Start-Process "$u/orders"
                return
            } catch { Start-Sleep -Seconds 1 }
        }
    } | Out-Null
}

Write-Host ""
Write-Host "Приложение: $Base  (база queue_demo, тестовая оплата)" -ForegroundColor Green
Write-Host "Вход: demo_teacher / demo-password-2026"
Write-Host "Инженерное демо во втором окне PowerShell:"
Write-Host "  .\db\demo\start_demo.ps1 -EngineeringDemo -Port $Port" -ForegroundColor Yellow
Write-Host "Остановить приложение: Ctrl+C"
Write-Host ""
& $python -m uvicorn main:app --port $Port
