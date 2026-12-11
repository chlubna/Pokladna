<#
.SYNOPSIS
    Spusti kompletni lokalni testovaci prostredi na Windows:
      1) Web objednavek (Cloudflare Worker + lokalni D1) na http://127.0.0.1:8787
      2) Pokladna (FastAPI + lokalni SQLite DB, mock tiskarna) na http://127.0.0.1:8000

    Vsechna data jsou ulozena v .local-test/ a .wrangler/ (zcela izolovano od produkce).

.EXAMPLE
    .\scripts\run_local_test.ps1
    .\scripts\run_local_test.ps1 -ResetDb
    .\scripts\run_local_test.ps1 -NoBrowser
    .\scripts\run_local_test.ps1 -PosOnly
#>
[CmdletBinding()]
param(
    [switch]$ResetDb,
    [switch]$NoBrowser,
    [switch]$PosOnly,
    [switch]$WebOnly,
    [int]$PosPort = 8000,
    [int]$WebPort = 8787,
    [string]$BindHost = "127.0.0.1"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$LocalBase = Join-Path $ProjectRoot ".local-test"
$LocalLogs = Join-Path $LocalBase "logs"
$LocalNodeExe = Join-Path $LocalBase "node\node.exe"
$WorkerScript = Join-Path $PSScriptRoot "local_worker_server.mjs"
$DevVarsPath = Join-Path $ProjectRoot ".dev.vars"
$LocalToken = "local-dev-token"

if (-not $WebOnly -and -not (Test-Path $VenvPython)) {
    throw "Lokalni .venv neexistuje ($VenvPython)."
}

# Najdi node.exe (prednostne portable v .local-test\node, jinak systemovy)
if (Test-Path $LocalNodeExe) {
    $NodeExe = $LocalNodeExe
} else {
    $cmdNode = Get-Command node -ErrorAction SilentlyContinue
    if ($cmdNode) { $NodeExe = $cmdNode.Source } else { $NodeExe = $null }
}

if (-not $PosOnly -and -not $NodeExe) {
    throw "Node.js nebyl nalezen ($LocalNodeExe ani v PATH)."
}

New-Item -ItemType Directory -Force -Path $LocalLogs | Out-Null

if (-not (Test-Path $DevVarsPath)) {
    Set-Content -Path $DevVarsPath -Value "POS_API_TOKEN=$LocalToken" -Encoding ASCII
}

if ($ResetDb) {
    Write-Host "==> Resetuji lokalni testovaci databaze (.local-test/data) ..." -ForegroundColor Yellow
    $posDataDir = Join-Path $LocalBase "data"
    if (Test-Path $posDataDir) { Remove-Item -Path $posDataDir -Recurse -Force }
}

$env:POKLADNA_BASE_DIR = $LocalBase
$env:POKLADNA_APP_DIR = $ProjectRoot
$env:LOCAL_WEB_HOST = $BindHost
$env:LOCAL_WEB_PORT = "$WebPort"
$env:LOCAL_WEB_DB_PATH = Join-Path $LocalBase "data\web_orders.db"
$env:POS_API_TOKEN = $LocalToken

Push-Location $ProjectRoot
$webProc = $null
try {
    if (-not $WebOnly) {
        Write-Host "==> Pripravuji lokalni testovaci databazi pokladny ($LocalBase\data\pokladna.db) ..." -ForegroundColor Cyan
        $initScript = @"
from pokladna.db import Database
db = Database()
for k, v in {
    'printer_mode': 'mock',
    'eet_enabled': '0',
    'smtp_host': '',
    'smtp_user': '',
    'smtp_password': '',
    'orders_beta_enabled': '1',
    'orders_cloud_url': 'http://127.0.0.1:$WebPort',
    'orders_api_token': '$LocalToken',
}.items():
    db.set_setting(k, v)
print('Lokalni test DB pripravena (mock tiskarna, EET vypnuto, napojeno na http://127.0.0.1:$WebPort).')
"@
        $initScript | & $VenvPython -
        if ($LASTEXITCODE -ne 0) {
            throw "Inicializace lokalni testovaci DB selhala."
        }
    }

    if (-not $PosOnly) {
        Write-Host "==> Spoustim lokalni web objednavek na http://${BindHost}:${WebPort} ..." -ForegroundColor Cyan
        $webOutLog = Join-Path $LocalLogs "web-orders.out.log"
        $webErrLog = Join-Path $LocalLogs "web-orders.err.log"
        if ($WebOnly) {
            if (-not $NoBrowser) {
                Start-Process "http://127.0.0.1:$WebPort"
            }
            & $NodeExe $WorkerScript
            exit $LASTEXITCODE
        }
        $webProc = Start-Process -FilePath $NodeExe `
            -ArgumentList @($WorkerScript) `
            -WorkingDirectory $ProjectRoot `
            -PassThru `
            -NoNewWindow `
            -RedirectStandardOutput $webOutLog `
            -RedirectStandardError $webErrLog

        # Pockame chvili, nez lokalni worker nastartuje
        Start-Sleep -Seconds 1
        if ($webProc.HasExited) {
            Write-Warning "Web objednavek se predcasne ukoncil. Posledni chyby:"
            if (Test-Path $webErrLog) { Get-Content $webErrLog -Tail 30 }
            throw "Spusteni lokalniho webu objednavek selhalo."
        }
        Write-Host "    Web objednavek bezi (PID $($webProc.Id), log: $webOutLog)" -ForegroundColor Green
    }

    Write-Host ""
    Write-Host "============================================================" -ForegroundColor Green
    if (-not $WebOnly) { Write-Host "  POKLADNA (test):   http://127.0.0.1:$PosPort" -ForegroundColor Green }
    if (-not $PosOnly) { Write-Host "  OBJEDNAVKY (test): http://127.0.0.1:$WebPort" -ForegroundColor Green }
    Write-Host "  Ukonceni obou serveru: Ctrl+C" -ForegroundColor Yellow
    Write-Host "============================================================" -ForegroundColor Green
    Write-Host ""

    if (-not $NoBrowser) {
        if (-not $PosOnly) { Start-Process "http://127.0.0.1:$WebPort" }
        if (-not $WebOnly) { Start-Process "http://127.0.0.1:$PosPort" }
    }

    & $VenvPython -m uvicorn pokladna.main:app --host $BindHost --port $PosPort --reload
}
finally {
    if ($webProc -and -not $webProc.HasExited) {
        Write-Host "`n==> Ukoncuji lokalni web objednavek (PID $($webProc.Id)) ..." -ForegroundColor Yellow
        # Ukoncime cely strom procesu (cmd -> node/workerd)
        & taskkill.exe /PID $webProc.Id /T /F 2>$null | Out-Null
    }
    Pop-Location
}
