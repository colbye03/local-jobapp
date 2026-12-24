# Open the local app installed in the Ubuntu WSL distribution.
$ErrorActionPreference = 'Stop'
$Wsl = Join-Path $env:WINDIR 'System32\wsl.exe'
& $Wsl -d Ubuntu --cd '~' --exec ./job-search-agent/.gmail-venv/bin/python ./job-search-agent/job_dashboard.py --open-browser
exit $LASTEXITCODE
