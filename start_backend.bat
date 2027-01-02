@echo off
call "%~dp0run.bat" -BackendOnly %*
exit /b %ERRORLEVEL%
