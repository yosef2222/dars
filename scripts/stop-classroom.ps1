$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$logFolder = Join-Path $projectRoot '.local\livekit'
$binaryPath = Join-Path $logFolder 'livekit-server.exe'
$managePath = Join-Path $projectRoot 'manage.py'
$stopFlag = Join-Path $projectRoot '.local\recording-worker.stop'
if (Test-Path -LiteralPath $logFolder) {
    'stop' | Set-Content -LiteralPath $stopFlag
    $deadline = (Get-Date).AddSeconds(12)
    do {
        $recorders = @(Get-CimInstance Win32_Process -Filter "name = 'python.exe'" | Where-Object { $_.CommandLine -and $_.CommandLine.Contains($managePath) -and $_.CommandLine.Contains('run_recording_worker') })
        if ($recorders.Count -eq 0) { break }
        Start-Sleep -Milliseconds 500
    } while ((Get-Date) -lt $deadline)
}
foreach ($process in (Get-CimInstance Win32_Process -Filter "name = 'python.exe' OR name = 'livekit-server.exe'")) {
    $isWorker = $process.CommandLine -and $process.CommandLine.Contains($managePath) -and ($process.CommandLine.Contains('run_classroom_worker') -or $process.CommandLine.Contains('run_recording_worker'))
    $isServer = $process.ExecutablePath -eq $binaryPath -and $process.CommandLine.Contains((Join-Path $logFolder 'livekit.yaml'))
    if ($isWorker -or $isServer) { Stop-Process -Id $process.ProcessId -ErrorAction SilentlyContinue }
}
Write-Output 'Stopped only verified video processes belonging to this project.'
