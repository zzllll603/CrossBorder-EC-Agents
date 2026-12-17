@echo off
rem Start one platform service in the current console.
setlocal EnableExtensions

rem Python defaults to the active Windows code page when stdout is a pipe. The
rem MCP startup message contains an emoji, which GBK cannot encode. Use UTF-8
rem consistently for this window, the child Python service and its log stream.
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

set "ROOT=%~dp0.."
for %%I in ("%ROOT%") do set "ROOT=%%~fI"
set "SERVICE=%~1"
set "PYTHON=%ROOT%\.venv\Scripts\python.exe"

if "%SERVICE%"=="" (
    echo Usage: scripts\run-service.cmd ^<erp^|mcp^|api^|rag^|frontend^>
    exit /b 2
)

if not exist "%PYTHON%" (
    echo [ERROR] Virtual environment not found: "%PYTHON%"
    echo Create it and install requirements before starting the services.
    exit /b 1
)

"%PYTHON%" "%ROOT%\scripts\tee_output.py" "%SERVICE%"
exit /b %ERRORLEVEL%
