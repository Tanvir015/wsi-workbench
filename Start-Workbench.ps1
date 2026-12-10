# Starts WSI Workbench on http://127.0.0.1:8765 (creates .venv on first run).
$ErrorActionPreference = 'Stop'
$project = $PSScriptRoot
Set-Location $project
$venvPython = Join-Path $project '.venv\Scripts\python.exe'

if (-not (Test-Path -LiteralPath $venvPython)) {
    Write-Host 'First run: creating the Python environment (needs internet once)...'
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) { & py -3.12 -m venv .venv; if ($LASTEXITCODE -ne 0) { & py -3 -m venv .venv } }
    else {
        $local = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'
        if (Test-Path $local) { & $local -m venv .venv } else { & python -m venv .venv }
    }
    if (-not (Test-Path -LiteralPath $venvPython)) { throw 'Install Python 3.11+ (python.org) and run this script again.' }
    & $venvPython -m pip install --upgrade pip
    & $venvPython -m pip install -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. Check the internet connection.' }
}

# Load local settings (admin password, demo accounts) from .env if present.
$envFile = Join-Path $project '.env'
if (Test-Path $envFile) {
    Get-Content $envFile | Where-Object { $_ -match '^\s*[^#].*=' } | ForEach-Object {
        $name, $value = $_ -split '=', 2
        Set-Item -Path "Env:$($name.Trim())" -Value $value.Trim()
    }
}

& $venvPython (Join-Path $project 'app.py') @args
exit $LASTEXITCODE
