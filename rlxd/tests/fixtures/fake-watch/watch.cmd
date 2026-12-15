@echo off
rem fake-watch/watch, for Windows: see watch and watch.ps1. cmd reads at most 1023
rem characters of a line: PowerShell reads and writes them whole.
powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0watch.ps1" %*
exit /b %ERRORLEVEL%
