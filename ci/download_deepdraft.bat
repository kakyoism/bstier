@echo off
setlocal EnableExtensions

where py >nul 2>&1
if not errorlevel 1 (
    py -3 "%~dp0download_deepdraft.py" %*
) else (
    python "%~dp0download_deepdraft.py" %*
)
exit /b %ERRORLEVEL%
