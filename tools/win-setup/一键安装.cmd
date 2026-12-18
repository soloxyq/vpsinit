@echo off
setlocal DisableDelayedExpansion
set "rc=1"
set "msiCode="
set "setup=%~dp0app\setup.ps1"
set "pkg=%~dp0app\package.ps1"
set "pwsh=%ProgramFiles%\PowerShell\7\pwsh.exe"
if defined ProgramW6432 set "pwsh=%ProgramW6432%\PowerShell\7\pwsh.exe"
set "msi=%~dp0app\packages\PowerShell-7.6.11-win-x64.msi"
if not exist "%setup%" goto missing
if /i not "%PROCESSOR_ARCHITECTURE%"=="AMD64" if /i not "%PROCESSOR_ARCHITEW6432%"=="AMD64" goto arch
set "drive=%~d0"
if "%drive:~0,2%"=="\\" goto network
if not exist "%pwsh%" goto install
call :version
if "%errorlevel%"=="0" goto setup

:install
if /i "%~1"=="-Check" goto runtime
"%SystemRoot%\System32\net.exe" use %drive% <nul >nul 2>&1 && goto network
if not exist "%msi%" goto damaged
for /f %%H in ('%SystemRoot%\System32\certutil.exe -hashfile "%msi%" SHA256') do (
    set "h=%%H"
    call :check_msi && goto verified
)
goto damaged

:verified
"%SystemRoot%\System32\msiexec.exe" /i "%msi%" /passive /norestart
set "msiCode=%errorlevel%"
if not exist "%pwsh%" goto runtime
call :version
if not "%errorlevel%"=="0" goto runtime

:setup
"%pwsh%" -NoProfile -ExecutionPolicy Bypass -File "%setup%" %*
set "rc=%errorlevel%"
goto done

:version
"%pwsh%" -NoProfile -NonInteractive -Command "if ($PSVersionTable.PSVersion -lt [version]'7.4') { exit 1 }"
exit /b %errorlevel%

:check_msi
setlocal EnableDelayedExpansion
if not defined h exit /b 1
if "!h:~63,1!"=="" exit /b 1
if not "!h:~64,1!"=="" exit /b 1
for /f "eol=0 delims=0123456789abcdefABCDEF" %%Z in ("!h!") do exit /b 1
"%SystemRoot%\System32\findstr.exe" /i /r /c:"PowerShell-.*Sha256='!h!'" <"!pkg!" >nul || exit /b 1
exit /b 0

:missing
set "setup=%~dp0setup.ps1"
set "issue=app\setup.ps1"
goto error
:arch
set "issue=AMD64"
goto error
:network
set "issue=UNC"
goto error
:damaged
set "issue=MSI"
goto error
:runtime
if defined msiCode echo [X] msiexec.exe ^(%msiCode%^)
set "issue=PowerShell 7.4"
:error
chcp 65001 >nul
"%SystemRoot%\System32\findstr.exe" /b /l /c:"# [X] %issue%" <"%setup%" 2>nul || echo [X] %issue%
:done
pause
exit /b %rc%
