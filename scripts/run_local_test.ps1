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
$WranglerCmd = Join-Path $LocalBase "wrangler\node_modules\.bin\wrangler.cmd"
$DevVarsPath = Join-Path $ProjectRoot ".dev.vars"
$LocalToken = "local-dev-token"

if (-not $WebOnly -and -not (Test-Path $VenvPython)) {
    throw "Lokalni .venv neexistuje ($VenvPython)."
}

# Pridani standardni cesty Node.js do PATH, pokud neni v aktualni session
$NodeDir = "C:\Program Files\nodejs"
if ((Test-Path $NodeDir) -and ($env:Path -notlike "*$NodeDir*")) {
    $env:Path = "$NodeDir;$env:Path"
}

if (-not $PosOnly -and -not (Test-Path $WranglerCmd)) {
    throw "Lokalni wrangler nebyl nalezen ($WranglerCmd)."
}

New-Item -ItemType Directory -Force -Path $LocalLogs | Out-Null

if (-not (Test-Path $DevVarsPath)) {
    Set-Content -Path $DevVarsPath -Value "POS_API_TOKEN=$LocalToken" -Encoding ASCII
}

if ($ResetDb) {
    Write-Host "==> Resetuji lokalni testovaci databaze (.local-test/data a .wrangler/state) ..." -ForegroundColor Yellow
    $posDataDir = Join-Path $LocalBase "data"
    $wranglerStateDir = Join-Path $ProjectRoot ".wrangler\state"
    if (Test-Path $posDataDir) { Remove-Item -Path $posDataDir -Recurse -Force }
    if (Test-Path $wranglerStateDir) { Remove-Item -Path $wranglerStateDir -Recurse -Force }
}

$env:POKLADNA_BASE_DIR = $LocalBase
$env:POKLADNA_APP_DIR = $ProjectRoot

Push-Location $ProjectRoot
$webProc = $null
try {
    if (-not $WebOnly) {
        Write-Host "==> Pripravuji lokalni testovaci databazi pokladny ($LocalBase\data\pokladna.db) ..." -ForegroundColor Cyan
        $initScript = @"
from pokladna.db import init_db, set_settings
init_db()
set_settings({
    'printer_mode': 'mock',
    'eet_enabled': '0',
    'smtp_host': '',
    'smtp_user': '',
    'smtp_password': '',
    'orders_beta_enabled': '1',
    'orders_cloud_url': 'http://127.0.0.1:$WebPort',
    'orders_api_token': '$LocalToken',
})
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
            & $WranglerCmd dev --local --ip $BindHost --port $WebPort
            exit $LASTEXITCODE
        }
        $webProc = Start-Process -FilePath $WranglerCmd `
            -ArgumentList @("dev", "--local", "--ip", $BindHost, "--port", "$WebPort") `
            -WorkingDirectory $ProjectRoot `
            -PassThru `
            -NoNewWindow `
            -RedirectStandardOutput $webOutLog `
            -RedirectStandardError $webErrLog

        # Pockame chvili, nez Wrangler nastartuje
        Start-Sleep -Seconds 3
        if ($webProc.HasExited) {
            Write-Warning "Web objednavek (wrangler) se predcasne ukoncil. Posledni chyby:"
            if (Test-Path $webErrLog) { Get-Content $webErrLog -Tail 30 }
            throw "Spusteni wrangler dev selhalo."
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
