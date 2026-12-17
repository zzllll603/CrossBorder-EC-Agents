@echo off
rem Launch the cross-border MCP server, Web API, RAG worker and frontend.
setlocal EnableExtensions

set "ROOT=%~dp0.."
for %%I in ("%ROOT%") do set "ROOT=%%~fI"
cd /d "%ROOT%"
set "PYTHON=%ROOT%\.venv\Scripts\python.exe"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

if not exist "%PYTHON%" (
    echo [ERROR] Virtual environment not found: "%PYTHON%"
    echo Create .venv and install requirements first.
    pause
    exit /b 1
)

if not exist "%ROOT%\frontend\node_modules" (
    echo [WARNING] frontend\node_modules is missing.
    echo Run: cd /d "%ROOT%\frontend" ^&^& npm install
    echo.
)

echo Starting services in separate CMD windows...
echo Make sure MongoDB, the RAG MySQL database, MinIO and Milvus are ready.
echo Logs will be appended under "%ROOT%\logs".

rem The legacy ERP API can still be started separately with run-service.cmd erp.
start "MCP Server" /D "%ROOT%" "%PYTHON%" "%ROOT%\scripts\tee_output.py" mcp
timeout /t 2 /nobreak >nul
start "Ecommerce Agent Web API" /D "%ROOT%" "%PYTHON%" "%ROOT%\scripts\tee_output.py" api
timeout /t 1 /nobreak >nul
start "RAG Ingestion Worker" /D "%ROOT%" "%PYTHON%" "%ROOT%\scripts\tee_output.py" rag
start "Ecommerce Agent Frontend" /D "%ROOT%" "%PYTHON%" "%ROOT%\scripts\tee_output.py" frontend

echo.
echo Four service windows were started.
echo Open http://localhost:3000 after the Frontend window reports its URL.
echo Press Ctrl+C in each service window to stop it and its child processes.
endlocal
