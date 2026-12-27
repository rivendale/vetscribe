@echo off
setlocal
cd /d "%~dp0\.." || (
  echo Failed to change directory to VetScribe folder.
  pause
  exit /b 1
)

set "HOST=127.0.0.1"
if not defined VETSCRIBE_PORT set "VETSCRIBE_PORT=8765"
set "PORT=%VETSCRIBE_PORT%"
if not defined VETSCRIBE_VAULT_DIR set "VETSCRIBE_VAULT_DIR=%USERPROFILE%\vetscribe-vault"

where py >nul 2>nul
if %errorlevel%==0 (
  set "SYS_PY=py -3"
) else (
  set "SYS_PY=python"
)

if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -I -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
  if errorlevel 1 (
    echo Existing .venv uses Python older than 3.11. Delete .venv and re-run after installing Python 3.11+.
    pause
    exit /b 1
  )
) else (
  %SYS_PY% -I -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
  if errorlevel 1 (
    echo Python 3.11+ is required. Install it from https://www.python.org/downloads/ and retry.
    pause
    exit /b 1
  )
  echo Creating local virtual environment in .venv ...
  %SYS_PY% -m venv .venv
  if errorlevel 1 (
    echo Failed to create .venv. Make sure Python 3.11+ is installed.
    pause
    exit /b 1
  )
)

".venv\Scripts\python.exe" -I -c "import vetscribe" >nul 2>nul
if errorlevel 1 (
  echo Installing VetScribe into .venv ...
  ".venv\Scripts\python.exe" -m pip install -e .
  if errorlevel 1 (
    echo Installation failed. Check your Python/pip/git environment.
    pause
    exit /b 1
  )
)

echo.
echo Starting VetScribe on http://%HOST%:%PORT%
".venv\Scripts\python.exe" -I -c "import os; print('Vault folder:', os.environ.get('VETSCRIBE_VAULT_DIR', ''))"
echo Press Ctrl+C to stop.
echo.
start "" /min cmd /c "timeout /t 3 /nobreak >nul & start http://%HOST%:%PORT%"
".venv\Scripts\python.exe" -m uvicorn --factory vetscribe.app:create_app --host %HOST% --port %PORT%
if errorlevel 1 pause
endlocal
