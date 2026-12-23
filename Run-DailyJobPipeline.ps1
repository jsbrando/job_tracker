#Requires -Version 5.1
<#
.SYNOPSIS
  Run the local daily job scan, tracker ingest, and cover-letter generation.

.EXAMPLE
  .\Run-DailyJobPipeline.ps1
  .\Run-DailyJobPipeline.ps1 -SkipScan -MinFit 85 -MaxCoverLetters 6
  .\Run-DailyJobPipeline.ps1 -MinBoardFit 65 -MinFit 85
  .\Run-DailyJobPipeline.ps1 -InstallScheduledTask
#>
[CmdletBinding()]
param(
    [switch]$SkipScan,
    [switch]$SkipCoverLetters,
    [int]$MinBoardFit = 65,
    [int]$MinFit = 85,
    [int]$MaxCoverLetters = 6,
    [string]$OllamaModel = "",
    [string]$JobId = "",
    [switch]$StartServer,
    [switch]$DryRun,
    [switch]$InstallScheduledTask
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

function Find-Python {
    $candidates = @()
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $candidates += $cmd.Source }
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) { $candidates += $py.Source }
    $localPy = Join-Path $env:LocalAppData "Programs\Python\Python314\python.exe"
    if (Test-Path $localPy) { $candidates += $localPy }
    foreach ($c in $candidates) {
        if ($c) { return $c }
    }
    return $null
}

function Test-Ollama {
    try {
        $r = Invoke-WebRequest -Uri "http://127.0.0.1:11434/api/tags" -UseBasicParsing -TimeoutSec 3
        return ($r.StatusCode -ge 200 -and $r.StatusCode -lt 300)
    } catch {
        return $false
    }
}

function Start-OllamaIfNeeded {
    if (Test-Ollama) {
        Write-Host "Ollama is running at http://127.0.0.1:11434"
        return
    }
    $ollama = Get-Command ollama -ErrorAction SilentlyContinue
    if (-not $ollama) {
        Write-Host "Ollama was not found on PATH. Cover letters will use the template fallback."
        return
    }
    Write-Host "Starting Ollama..."
    Start-Process -FilePath $ollama.Source -ArgumentList "serve" -WindowStyle Hidden | Out-Null
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Seconds 1
        if (Test-Ollama) {
            Write-Host "Ollama started."
            return
        }
    }
    Write-Host "Ollama did not become ready. Cover letters will use the template fallback."
}

function Install-WeekdayTask {
    $script = Join-Path $Root "Run-DailyJobPipeline.ps1"
    $taskName = "JobTracker Daily Pipeline"
    $arg = "-NoProfile -ExecutionPolicy Bypass -File `"$script`" -StartServer"
    $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arg -WorkingDirectory $Root
    $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At 6:30AM
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    Write-Host "Registered scheduled task '$taskName' for weekdays at 6:30 AM."
}

if ($InstallScheduledTask) {
    Install-WeekdayTask
    return
}

$python = Find-Python
if (-not $python) {
    Write-Error "Could not find Python. Install Python 3 or add it to PATH (python, py, or %LocalAppData%\Programs\Python\Python314\python.exe)."
    exit 1
}

if (-not $SkipCoverLetters) {
    Start-OllamaIfNeeded
}

if ($StartServer) {
    $healthOk = $false
    foreach ($port in 8765..8775) {
        try {
            $h = Invoke-RestMethod -Uri "http://127.0.0.1:$port/api/health" -TimeoutSec 1
            if ($h.app -eq "job-tracker") { $healthOk = $true; break }
        } catch { }
    }
    if (-not $healthOk) {
        Write-Host "Starting Job Tracker server..."
        Start-Process -FilePath $python -ArgumentList "server.py" -WorkingDirectory $Root | Out-Null
        Start-Sleep -Seconds 2
    } else {
        Write-Host "Job Tracker is already running."
    }
}

$pyArgs = @("pipeline.py")
if ($SkipScan) { $pyArgs += "--skip-scan" }
if ($SkipCoverLetters) { $pyArgs += "--skip-cover-letters" }
if ($PSBoundParameters.ContainsKey("MinBoardFit")) { $pyArgs += @("--min-board-fit", "$MinBoardFit") }
if ($PSBoundParameters.ContainsKey("MinFit")) { $pyArgs += @("--min-fit", "$MinFit") }
if ($PSBoundParameters.ContainsKey("MaxCoverLetters")) { $pyArgs += @("--max-cover-letters", "$MaxCoverLetters") }
if ($OllamaModel) { $pyArgs += @("--ollama-model", $OllamaModel) }
if ($JobId) { $pyArgs += @("--job-id", $JobId) }
if ($DryRun) { $pyArgs += "--dry-run" }

Write-Host "Using Python: $python"
& $python @pyArgs
exit $LASTEXITCODE
