@echo off
setlocal DisableDelayedExpansion
pwsh.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0export.ps1" %*
set "rc=%errorlevel%"
pause
exit /b %rc%
