$ErrorActionPreference = 'Stop'
$scriptPath = Join-Path $PSScriptRoot 'package_function.py'
if (Test-Path (Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe')) {
    & (Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe') $scriptPath
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    & python $scriptPath
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3 $scriptPath
} else {
    throw 'Python 3 with pip is required.'
}
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }