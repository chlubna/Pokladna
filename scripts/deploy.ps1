<#
.SYNOPSIS
    Nasadi aktualni lokalni zmeny pokladny na Debian server (POKLADNA),
    restartuje sluzbu, spusti testy a volitelne udela git commit + push na serveru.

.EXAMPLE
    .\scripts\deploy.ps1
    .\scripts\deploy.ps1 -CommitMessage "Update UI"
    .\scripts\deploy.ps1 -CommitMessage "Docs only" -NoRestart -SkipTests
#>
[CmdletBinding()]
param(
    [string]$CommitMessage = "",
    [switch]$NoRestart,
    [switch]$SkipTests,
    [switch]$NoPush,
    [string]$Target = "pokladna@100.95.234.63",
    [string]$RemoteDir = "/opt/pokladna/app"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Push-Location $ProjectRoot

try {
    $Items = @(
        "pokladna",
        "static",
        "scripts",
        "deploy",
        "docs",
        "tests",
        "web-orders",
        "wrangler.jsonc",
        ".agents",
        "AGENTS.md",
        "TODO_ZITRA.md",
        "requirements.txt",
        ".gitignore"
    ) | Where-Object { Test-Path $_ }

    $tmpTar = Join-Path $env:TEMP "pokladna-deploy.tar.gz"
    if (Test-Path $tmpTar) { Remove-Item $tmpTar -Force }

    Write-Host "==> Balim a nahravam soubory na $Target`:$RemoteDir ..." -ForegroundColor Cyan
    $tarArgs = @(
        "--exclude=__pycache__",
        "--exclude=*.pyc",
        "--exclude=.pytest_cache",
        "-czf", $tmpTar
    ) + $Items

    & tar.exe @tarArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Vytvoreni archivu pres tar.exe selhalo (exit code $LASTEXITCODE)."
    }

    & scp -o BatchMode=yes $tmpTar "${Target}:/tmp/pokladna-deploy.tar.gz"
    if ($LASTEXITCODE -ne 0) {
        throw "Nahrani archivu pres scp selhalo (exit code $LASTEXITCODE)."
    }

    & ssh -o BatchMode=yes $Target "tar -xzf /tmp/pokladna-deploy.tar.gz -C $RemoteDir && rm -f /tmp/pokladna-deploy.tar.gz"
    if ($LASTEXITCODE -ne 0) {
        throw "Rozbaleni archivu na Debianu selhalo (exit code $LASTEXITCODE)."
    }

    if (-not $SkipTests) {
        Write-Host "==> Spoustim pytest na Debianu (pred restartem sluzby) ..." -ForegroundColor Cyan
        & ssh -o BatchMode=yes $Target "cd $RemoteDir && /opt/pokladna/venv/bin/python -m pytest -v"
        if ($LASTEXITCODE -ne 0) {
            throw "Testy pytest selhaly! Sluzba nebyla restartovana."
        }
    }

    if (-not $NoRestart) {
        Write-Host "==> Restartuji pokladna.service ..." -ForegroundColor Cyan
        & ssh -o BatchMode=yes $Target "sudo systemctl restart pokladna.service && systemctl is-active pokladna.service"
        if ($LASTEXITCODE -ne 0) {
            throw "Restart pokladna.service selhal."
        }
    }

    if ($CommitMessage) {
        Write-Host "==> Ukladam zmeny do Gitu na Debianu ..." -ForegroundColor Cyan
        $escapedMsg = $CommitMessage.Replace("'", "'`"'`"'")
        $pushCmd = if ($NoPush) { "" } else { " && (if git remote get-url origin >/dev/null 2>&1; then git push origin main; fi)" }
        $gitCmd = "cd $RemoteDir && git add -A && (git diff --cached --quiet && echo 'Zadne zmeny ke commitu.' || (git commit -m '$escapedMsg'$pushCmd))"
        & ssh -o BatchMode=yes $Target $gitCmd
        if ($LASTEXITCODE -ne 0) {
            throw "Git commit/push na Debianu selhal."
        }
    }

    Write-Host "==> Hotovo!" -ForegroundColor Green
}
finally {
    if ($tmpTar -and (Test-Path $tmpTar)) { Remove-Item $tmpTar -Force }
    Pop-Location
}
