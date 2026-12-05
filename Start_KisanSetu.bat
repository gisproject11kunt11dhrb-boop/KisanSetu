@echo off
chcp 65001 >nul
set "PYTHONUTF8=1"
cd /d "%~dp0"

echo ========================================================
echo    Kisan-Setu Voice Ledger - One-Click Launcher
echo ========================================================

:: If already running, open browser immediately
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8000/health -TimeoutSec 2; if ($r.StatusCode -eq 200) { exit 0 } else { exit 1 } } catch { exit 1 }"
if %errorlevel% equ 0 (
  echo App is already running. Opening browser...
  start "" "http://127.0.0.1:8000"
  exit /b 0
)

:: Create .env from template on first run
if not exist ".env" (
  if exist ".env.example" (
    echo Creating .env from .env.example - edit it to change GCP project...
    copy /Y ".env.example" ".env" >nul
  )
)

:: Optional: use a service-account key if one was placed in credentials\ (never committed)
if exist "%~dp0credentials\client_sa_key.json" (
  set "GOOGLE_APPLICATION_CREDENTIALS=%~dp0credentials\client_sa_key.json"
)

:: Check or auto-install uv package manager
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
set "UV_CMD=uv"
where uv >nul 2>nul
if %errorlevel% neq 0 (
  if exist "%USERPROFILE%\.local\bin\uv.exe" (
    set "UV_CMD=%USERPROFILE%\.local\bin\uv.exe"
  ) else (
    echo [1/4] Installing runtime manager - first run only...
    powershell -NoProfile -ExecutionPolicy ByPass -Command "irm https://astral.sh/uv/install.ps1 | iex"
    set "UV_CMD=%USERPROFILE%\.local\bin\uv.exe"
  )
)

:: Check or auto-install Python 3.12 + backend dependencies
if not exist "backend\.venv\Scripts\uvicorn.exe" (
  echo [2/4] Installing Python 3.12 and app requirements - first run takes 1-2 mins...
  "%UV_CMD%" venv --python 3.12 "backend\.venv"
  if errorlevel 1 (
    echo [ERROR] Could not set up Python 3.12. Please check internet connection.
    pause
    exit /b 1
  )
  "%UV_CMD%" pip install --python "backend\.venv\Scripts\python.exe" -r "backend\requirements.txt"
  if errorlevel 1 (
    echo [ERROR] Could not install required packages. Please check internet connection.
    pause
    exit /b 1
  )
)

:: Build frontend if dist is missing (requires Node.js 20+)
if not exist "frontend\dist\index.html" (
  where npm >nul 2>nul
  if errorlevel 1 (
    echo [ERROR] Node.js 20+ is required to build the UI. Install from https://nodejs.org and re-run.
    pause
    exit /b 1
  )
  echo [3/4] Building web UI - first run only...
  pushd frontend
  call npm install
  if errorlevel 1 ( popd & echo [ERROR] npm install failed. & pause & exit /b 1 )
  call npm run build
  if errorlevel 1 ( popd & echo [ERROR] npm run build failed. & pause & exit /b 1 )
  popd
)

echo [4/4] Starting Kisan-Setu... Your browser will open automatically once ready.
echo Keep this window open during the demo. Close this window to stop the app.
echo.

:: Wait silently until server passes /health, then open Chrome or default browser
start /b powershell -NoProfile -WindowStyle Hidden -Command "for ($i=0; $i -lt 90; $i++) { try { $r = Invoke-WebRequest -UseBasicParsing http://127.0.0.1:8000/health -TimeoutSec 2; if ($r.StatusCode -eq 200) { Start-Process 'http://127.0.0.1:8000'; break } } catch {}; Start-Sleep -Milliseconds 500 }"

cd /d "%~dp0backend"
".venv\Scripts\uvicorn.exe" app.main:app --host 127.0.0.1 --port 8000
pause
