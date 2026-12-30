@echo off
rem One-click install: creates venv, installs dependencies, prepares .env/model/SDK, starts service and opens browser.
rem Usage: install.cmd [-Dev] [-Force] [-SkipModel] [-SkipSdk] [-SdkZip path] [-PipIndex url] [-Autostart] [-LocalOnly] [-NoFirewall] [-NoStart] [-NoBrowser] [-Check]
setlocal
chcp 65001 >nul
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1" %*
set "EC=%ERRORLEVEL%"
echo.
if /I "%INSTALL_NO_PAUSE%"=="1" exit /b %EC%
pause
exit /b %EC%
