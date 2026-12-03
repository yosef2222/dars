$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
$binaryPath = Join-Path $projectRoot '.local\livekit\livekit-server.exe'
$configPath = Join-Path $projectRoot '.local\livekit\livekit.yaml'
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
$managePath = Join-Path $projectRoot 'manage.py'
if (-not (Test-Path -LiteralPath $binaryPath)) { throw 'Run scripts/setup_livekit.py first.' }
$logFolder = Join-Path $projectRoot '.local\livekit'
$listener = Get-NetTCPConnection -LocalPort 7880 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($listener) {
    $runningServer = Get-CimInstance Win32_Process -Filter ("ProcessId = " + $listener.OwningProcess)
    if ($runningServer.ExecutablePath -ne $binaryPath) { throw 'Port 7880 is used by another application; it was not changed.' }
}
if (-not $listener) {
    $serverProcess = Start-Process -FilePath $binaryPath -ArgumentList @('--config', ('"' + $configPath + '"')) -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logFolder 'server.log') -RedirectStandardError (Join-Path $logFolder 'server-error.log')
    $serverProcess.Id | Set-Content -LiteralPath (Join-Path $logFolder 'server.pid')
}
$workerRunning = Get-CimInstance Win32_Process -Filter "name = 'python.exe'" | Where-Object { $_.CommandLine -like ('*' + $managePath + '*run_classroom_worker*') }
if (-not $workerRunning) {
    $workerProcess = Start-Process -FilePath $pythonPath -ArgumentList @('-u', ('"' + $managePath + '"'), 'run_classroom_worker', '--interval', '5') -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logFolder 'worker.log') -RedirectStandardError (Join-Path $logFolder 'worker-error.log')
    $workerProcess.Id | Set-Content -LiteralPath (Join-Path $logFolder 'worker.pid')
}
$recordingMode = & $pythonPath -c "import os; os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings'); from django.conf import settings; print(settings.RECORDING_MODE)"
if ($recordingMode -eq 'local-sdk') {
    $recorderRunning = Get-CimInstance Win32_Process -Filter "name = 'python.exe'" | Where-Object { $_.CommandLine -like ('*' + $managePath + '*run_recording_worker*') }
    if (-not $recorderRunning) {
        $stopFlag = Join-Path $projectRoot '.local\recording-worker.stop'
        if (Test-Path -LiteralPath $stopFlag) { Remove-Item -LiteralPath $stopFlag }
        $recorderProcess = Start-Process -FilePath $pythonPath -ArgumentList @('-u', ('"' + $managePath + '"'), 'run_recording_worker') -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $logFolder 'recorder.log') -RedirectStandardError (Join-Path $logFolder 'recorder-error.log')
        $recorderProcess.Id | Set-Content -LiteralPath (Join-Path $logFolder 'recorder.pid')
    }
}
Write-Output 'Local media and cleanup workers started; audio worker enabled only in local-sdk mode. Restart Django after initial configuration.'
