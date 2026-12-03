$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
if (-not (Test-Path -LiteralPath '.venv\Scripts\python.exe')) {
    py -3.12 -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.12 environment creation failed.' }
}
& .\.venv\Scripts\python.exe -X utf8 -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
& .\.venv\Scripts\python.exe scripts\local_database.py
if ($LASTEXITCODE -ne 0) { throw 'Database setup failed. See docs/06-running.md.' }
& .\.venv\Scripts\python.exe manage.py compile_translations
if ($LASTEXITCODE -ne 0) { throw 'Translation compilation failed.' }
& .\.venv\Scripts\python.exe manage.py migrate
if ($LASTEXITCODE -ne 0) { throw 'Database migration failed.' }
& .\.venv\Scripts\python.exe manage.py check
if ($LASTEXITCODE -ne 0) { throw 'Project checks failed.' }
Write-Output 'Ready. Run scripts\start.ps1 to open the local application.'

