@echo off
cd /d "%~dp0"
echo Starting Odoo 17 and PostgreSQL (first time downloads about 1 GB)...
docker compose up -d
if errorlevel 1 (
  echo.
  echo Docker is not running. Open Docker Desktop, wait until it says "running", then double-click this again.
  pause
  exit /b 1
)
echo Waiting for Odoo to start...
timeout /t 25 /nobreak >nul
start http://localhost:8069
echo.
echo In the browser: create a database (tick "Demo data"), then Apps - remove the "Apps" filter - search "Room" - Activate.
echo To stop Odoo later: double-click stop-odoo.bat
pause
