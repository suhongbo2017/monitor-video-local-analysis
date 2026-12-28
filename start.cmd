@echo off
rem Start/keep the 127.0.0.1:8000 service resident (idempotent; never starts a second instance).
rem Usage: start.cmd [-Status | -Stop | -InstallAutostart | -UninstallAutostart]
setlocal
chcp 65001 >nul
cd /d "%~dp0"
powershell.exe -noProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start.ps1" %*
exit /b %ERRORLEVEL%
