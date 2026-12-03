$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$env:PYTHONPATH = Join-Path $projectRoot 'src'
$env:PYTHONIOENCODING = 'utf-8'

function Find-PythonRuntime {
    $candidates = New-Object System.Collections.Generic.List[string]
    if ($env:AGENT_QUOTA_PYTHON) { $candidates.Add($env:AGENT_QUOTA_PYTHON) }

    foreach ($cmd in (Get-Command python.exe -All -ErrorAction SilentlyContinue)) {
        if ($cmd.Source -and $cmd.Source -notlike '*\WindowsApps\*') {
            $candidates.Add($cmd.Source)
        }
    }

    foreach ($regRoot in @('HKCU:\Software\Python\PythonCore', 'HKLM:\Software\Python\PythonCore')) {
        if (Test-Path $regRoot) {
            Get-ChildItem $regRoot -ErrorAction SilentlyContinue | Sort-Object PSChildName -Descending | ForEach-Object {
                $installPathKey = Join-Path $_.PSPath 'InstallPath'
                if (Test-Path $installPathKey) {
                    $dir = (Get-ItemProperty $installPathKey -ErrorAction SilentlyContinue).'(default)'
                    if ($dir) { $candidates.Add((Join-Path $dir 'python.exe')) }
                }
            }
        }
    }

    foreach ($cand in $candidates) {
        if ($cand -and (Test-Path -LiteralPath $cand -PathType Leaf)) {
            return (Resolve-Path -LiteralPath $cand).Path
        }
    }
    return $null
}

$python = Find-PythonRuntime
if ($python) {
    & $python -m agent_quota.cli sync --quiet
    exit $LASTEXITCODE
}

$uv = Get-Command uv -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source
if ($uv) {
    & $uv run --no-sync --project $projectRoot python -m agent_quota.cli sync --quiet
    exit $LASTEXITCODE
}

throw 'No usable Python 3.11+ or uv runtime found. Set AGENT_QUOTA_PYTHON or install Python / uv.'
