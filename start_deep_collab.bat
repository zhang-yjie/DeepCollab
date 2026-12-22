@echo off
rem ============================================================
rem  Deep Collab - One-click desktop launcher (Windows)
rem  Double-click to start backend + frontend + Electron window.
rem  Closing this console window stops everything (concurrently -k).
rem  Usage:  start_deep_collab.bat            (dev mode)
rem          start_deep_collab.bat prod       (build then run packaged dist)
rem ============================================================
setlocal
cd /d "%~dp0"
title Deep Collab Desktop

echo ============================================
echo   Deep Collab one-click launcher
echo ============================================

rem --- dependency checks -------------------------------------
where node >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Node.js not found. Please install Node.js 18+ first.
  pause
  exit /b 1
)
where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python not found. Please install Python 3.10+ first.
  pause
  exit /b 1
)

rem --- already-running guard ----------------------------------
if /i not "%1"=="prod" (
  node scripts\check_running.mjs
  if errorlevel 1 (
    echo [INFO] Deep Collab is already running. Skip launch.
    echo [INFO] Close the running instance first to restart it.
    pause
    exit /b 0
  )
)

rem --- first-run dependency install ---------------------------
if not exist "node_modules" (
  echo [INFO] First run: installing npm dependencies...
  call npm install
  if errorlevel 1 (
    echo [ERROR] npm install failed. Check network and retry.
    pause
    exit /b 1
  )
)

rem --- launch -------------------------------------------------
echo [INFO] Starting backend + frontend + desktop window ...
echo [INFO] Close this window to stop the application.
echo.
if /i "%1"=="prod" (
  call npm run app:prod
) else (
  call npm run dev
)

echo.
echo [INFO] Application exited.
pause
endlocal
