$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
if (-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')) { throw 'Run scripts\setup.ps1 first.' }
& .\.venv\Scripts\python.exe scripts\local_database.py
if ($LASTEXITCODE -ne 0) { throw 'Could not start project database.' }
& .\.venv\Scripts\python.exe manage.py compile_translations
if ($LASTEXITCODE -ne 0) { throw 'Could not compile translations.' }
& .\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8765

