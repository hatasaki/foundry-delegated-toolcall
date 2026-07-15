$ErrorActionPreference = 'Stop'
$scriptPath = Join-Path $PSScriptRoot 'postprovision.py'
if (Get-Command python -ErrorAction SilentlyContinue) {
    & python $scriptPath
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3 $scriptPath
} else {
    throw 'Python 3 is required.'
}
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
