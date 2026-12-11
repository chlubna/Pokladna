<#
.SYNOPSIS
    Spusti pytest lokalne na Windows v izolovanem .venv.

.EXAMPLE
    .\scripts\test_local.ps1
    .\scripts\test_local.ps1 -PytestArgs @("-k", "orders")
#>
[CmdletBinding()]
param(
    [string[]]$PytestArgs = @("-v")
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $VenvPython)) {
    throw "Lokalni .venv neexistuje ($VenvPython). Nejprve vytvor virtualni prostredi."
}

Push-Location $ProjectRoot
try {
    $env:POKLADNA_BASE_DIR = Join-Path $ProjectRoot ".local-test\pytest-base"
    $env:POKLADNA_APP_DIR = $ProjectRoot
    & $VenvPython -m pytest @PytestArgs
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
