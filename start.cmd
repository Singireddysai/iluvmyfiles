@echo off
rem Start the installed app on this laptop. FastAPI serves the built UI and local REST API.
rem Run setup.cmd first. Closing this server stops the UI until start.cmd is run again.
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo Run setup.cmd to install the backend first.
    exit /b 1
)
if not exist "frontend\dist\index.html" (
    echo Run setup.cmd to build the frontend first.
    exit /b 1
)

rem Use a single API process because it owns the in-memory queues and the SQLite job store.
echo Workspace: http://127.0.0.1:8000
echo API documentation: http://127.0.0.1:8000/docs
".venv\Scripts\python.exe" -m uvicorn backend.app.main:create_app --factory --host 127.0.0.1 --port 8000
exit /b %errorlevel%
