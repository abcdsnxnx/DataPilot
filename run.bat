@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_datapilot.ps1" %*
exit /b %ERRORLEVEL%
