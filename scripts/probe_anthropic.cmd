@echo off
setlocal
cd /d "%~dp0"
set URL=http://10.80.25.31:31079/v1/messages
set MODEL=deepseek-v4-flash-local
if not "%~1"=="" set URL=%~1
if not "%~2"=="" set MODEL=%~2

set /p KEY=Enter API key, then press Enter: 
if "%KEY%"=="" (
  echo no key entered
  pause
  exit /b 1
)

>probe_body.json echo {"model":"%MODEL%","max_tokens":1,"messages":[{"role":"user","content":"ping"}]}

echo.
echo URL   = %URL%
echo MODEL = %MODEL%
echo.
echo === [1/3] x-api-key only ===
curl.exe -sS -i --max-time 20 -X POST "%URL%" -H "content-type: application/json" -H "anthropic-version: 2023-06-01" -H "x-api-key: %KEY%" -d @probe_body.json
echo.
echo === [2/3] Authorization Bearer only ===
curl.exe -sS -i --max-time 20 -X POST "%URL%" -H "content-type: application/json" -H "anthropic-version: 2023-06-01" -H "Authorization: Bearer %KEY%" -d @probe_body.json
echo.
echo === [3/3] both headers ===
curl.exe -sS -i --max-time 20 -X POST "%URL%" -H "content-type: application/json" -H "anthropic-version: 2023-06-01" -H "x-api-key: %KEY%" -H "Authorization: Bearer %KEY%" -d @probe_body.json
echo.
del probe_body.json 2>nul
echo === finished ===
pause
endlocal
