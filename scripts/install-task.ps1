param(
    [int]$IntervalMinutes = 5,
    [string]$PythonW = '',
    [switch]$Uninstall
)

$ErrorActionPreference = 'Stop'
$taskName = 'AgentQuotaSync'

if ($Uninstall) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    Write-Host "Removed scheduled task '$taskName'."
    exit 0
}

function Find-PythonW {
    param([string]$Explicit)

    $candidates = New-Object System.Collections.Generic.List[string]
    if ($Explicit) { $candidates.Add($Explicit) }
    if ($env:AGENT_QUOTA_PYTHONW) { $candidates.Add($env:AGENT_QUOTA_PYTHONW) }

    foreach ($cmd in (Get-Command pythonw.exe -All -ErrorAction SilentlyContinue)) {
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
                    if ($dir) { $candidates.Add((Join-Path $dir 'pythonw.exe')) }
                }
            }
        }
    }

    $uv = Get-Command uv -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source
    if ($uv) {
        try {
            $uvPy = (& $uv python find 2>$null | Select-Object -First 1)
            if ($uvPy) {
                $candidates.Add((Join-Path (Split-Path -Parent $uvPy.Trim()) 'pythonw.exe'))
            }
        } catch {}
    }

    foreach ($cand in $candidates) {
        if ($cand -and (Test-Path -LiteralPath $cand -PathType Leaf)) {
            return (Resolve-Path -LiteralPath $cand).Path
        }
    }
    return $null
}

$projectRoot = Split-Path -Parent $PSScriptRoot
$pywScript = Join-Path $PSScriptRoot 'run-sync.pyw'
$psScript = Join-Path $PSScriptRoot 'run-sync.ps1'

$resolvedPythonW = Find-PythonW -Explicit $PythonW
$user = "$env:USERDOMAIN\$env:USERNAME"

if ($resolvedPythonW -and (Test-Path $pywScript)) {
    $scriptPath = $pywScript
    $action = New-ScheduledTaskAction -Execute $resolvedPythonW -Argument "`"$pywScript`"" -WorkingDirectory $projectRoot
    $modeLabel = "windowless pythonw ($resolvedPythonW)"
} elseif (Test-Path $psScript) {
    $scriptPath = $psScript
    $powershell = Join-Path $env:WINDIR 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $arguments = "--headless `"$powershell`" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$psScript`""
    $action = New-ScheduledTaskAction -Execute (Join-Path $env:WINDIR 'System32\conhost.exe') -Argument $arguments -WorkingDirectory $projectRoot
    $modeLabel = 'silent headless conhost'
} else {
    throw "Missing sync script under: $PSScriptRoot"
}

$triggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $user
$triggerLogon.Delay = 'PT30S'
$triggerRepeat = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
    -RepetitionInterval (New-TimeSpan -Minutes ([Math]::Max(2, $IntervalMinutes))) `
    -RepetitionDuration (New-TimeSpan -Days 3650)

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -Priority 7 `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 2) `
    -MultipleInstances IgnoreNew

$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

Register-ScheduledTask `
    -TaskName $taskName `
    -Action $action `
    -Trigger @($triggerLogon, $triggerRepeat) `
    -Settings $settings `
    -Principal $principal `
    -Description "Periodically collects local coding agent quotas and writes ~/.verre/rate-limits.json. Script: $scriptPath" `
    -Force | Out-Null

Write-Host "Installed scheduled task '$taskName' (every $IntervalMinutes min, $modeLabel)."
