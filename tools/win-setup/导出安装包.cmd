@echo off
setlocal DisableDelayedExpansion
set "pwsh=pwsh.exe"
if exist "%ProgramFiles%\PowerShell\7\pwsh.exe" set "pwsh=%ProgramFiles%\PowerShell\7\pwsh.exe"
if defined ProgramW6432 if exist "%ProgramW6432%\PowerShell\7\pwsh.exe" set "pwsh=%ProgramW6432%\PowerShell\7\pwsh.exe"
"%pwsh%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0export.ps1" %*
set "rc=%errorlevel%"
pause
exit /b %rc%
