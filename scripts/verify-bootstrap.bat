@echo off
cd /d E:\personel\superguy\DeepCollab
call node node_modules\vitest\vitest.mjs run src/__tests__/bootstrap-retry.test.ts > logs\bootstrap-single.log 2>&1
echo SINGLE_EXIT=%ERRORLEVEL% >> logs\bootstrap-single.log
call node node_modules\vitest\vitest.mjs run > logs\bootstrap-full.log 2>&1
echo FULL_EXIT=%ERRORLEVEL% >> logs\bootstrap-full.log
call node node_modules\typescript\bin\tsc -b > logs\bootstrap-tsc.log 2>&1
echo TSC_EXIT=%ERRORLEVEL% >> logs\bootstrap-tsc.log
call python -m pytest tests -q > logs\bootstrap-pytest.log 2>&1
echo PYTEST_EXIT=%ERRORLEVEL% >> logs\bootstrap-pytest.log
echo ALL_DONE >> logs\bootstrap-single.log
