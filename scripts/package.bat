@echo off
setlocal
cd /d "%~dp0.."

echo ============================================
echo   Deep Collab release packaging
echo   1/3 golden tests   2/3 frontend tests   3/3 package
echo ============================================
echo.

echo [1/3] Running golden tests ...
python scripts/run_golden_cycle.py
if errorlevel 1 goto :fail

echo.
echo [2/3] Running frontend tests ...
call npm test -- --run
if errorlevel 1 goto :fail

echo.
echo [3/3] Packaging portable zip (takes 2-4 min) ...
python scripts/package_portable.py --out-dir "D:\soft\deepCollab"
if errorlevel 1 goto :fail

echo.
echo ============================================
echo   DONE: D:\soft\deepCollab\DeepCollab-portable-win-x64.zip
echo   Send this zip to users. Upgrade = extract-overwrite.
echo ============================================
echo.
set /p COMMIT_MSG=Commit changes now? Type a message or press Enter to skip: 
if not "%COMMIT_MSG%"=="" (
  git add -A
  git commit -m "%COMMIT_MSG%"
  if errorlevel 1 echo Commit failed or nothing to commit.
)
echo.
pause
exit /b 0

:fail
echo.
echo [FAIL] Verification failed - packaging aborted.
pause
exit /b 1
