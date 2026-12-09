@echo off
rem Windows setup. Run this from Explorer or a terminal with Python and Node.js installed.
rem It creates .venv, installs the declared packages, and builds frontend\dist for start.cmd.
setlocal
cd /d "%~dp0" || exit /b 1

where python.exe >nul 2>&1 || (echo Python was not found. Install Python 3.12 and put it on PATH. & exit /b 1)
where npm.cmd >nul 2>&1 || (echo npm was not found. Install Node.js 20.17 or newer. & exit /b 1)

rem Call the venv's interpreter directly so activation and absolute paths are unnecessary.
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv || exit /b 1
)
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r backend\requirements.txt || exit /b 1

rem The lockfile keeps React and Vite repeatable across setups.
pushd frontend || exit /b 1
call npm.cmd ci --no-audit --no-fund
if errorlevel 1 (
    popd
    exit /b 1
)
call npm.cmd run build
if errorlevel 1 (
    popd
    exit /b 1
)
popd
echo Setup complete. Run start.cmd and open http://127.0.0.1:8000
exit /b 0
