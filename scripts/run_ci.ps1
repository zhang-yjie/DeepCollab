# 差距 2（评审记录 02 §四）：本地一键 CI（Windows PowerShell）——
# 与 .github/workflows/ci.yml 同一套验证：后端 pytest（排除 live）+ 前端 vitest + tsc + vite build。
# 通过数从 pytest 产物自动解析写入 docs/ci-status.md（废除文档手写数字）。
#
# NOTE: PowerShell 5.1 按系统 ANSI 码页读取 .ps1（UTF-8 中文会乱码），
# 本脚本刻意保持 ASCII-only 输出；ci-status.md 同为 ASCII。
#
# 用法：powershell -ExecutionPolicy Bypass -File scripts/run_ci.ps1
# 退出码：0 = 全绿；1 = 任一环节失败。

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$failed = $false

Write-Host "===== 1/7 event type sync check (C18) =====" -ForegroundColor Cyan
python scripts/check_event_types.py
if ($LASTEXITCODE -ne 0) { $failed = $true; Write-Host "[FAIL] event type sync check" -ForegroundColor Red }

Write-Host "===== 2/7 api key leak check (C16) =====" -ForegroundColor Cyan
python scripts/check_key_leak.py
if ($LASTEXITCODE -ne 0) { $failed = $true; Write-Host "[FAIL] api key leak check" -ForegroundColor Red }

Write-Host "===== 3/7 backend: pytest (exclude tests/live) =====" -ForegroundColor Cyan
python -m pytest tests/ --ignore=tests/live -q 2>&1 | Tee-Object -FilePath pytest.out
if ($LASTEXITCODE -ne 0) { $failed = $true; Write-Host "[FAIL] pytest" -ForegroundColor Red }

Write-Host "===== 4/7 frontend: vitest =====" -ForegroundColor Cyan
npx vitest run
if ($LASTEXITCODE -ne 0) { $failed = $true; Write-Host "[FAIL] vitest" -ForegroundColor Red }

Write-Host "===== 5/7 frontend: tsc -b =====" -ForegroundColor Cyan
npx tsc -b
if ($LASTEXITCODE -ne 0) { $failed = $true; Write-Host "[FAIL] tsc" -ForegroundColor Red }

Write-Host "===== 6/7 frontend: vite build =====" -ForegroundColor Cyan
npx vite build
if ($LASTEXITCODE -ne 0) { $failed = $true; Write-Host "[FAIL] vite build" -ForegroundColor Red }

# 5. 通过数自动记录（从 pytest 产物解析，废除手写数字）
if (Test-Path pytest.out) {
    $tail = Get-Content pytest.out | Select-Object -Last 1
    if ($tail -match "(\d+) passed") {
        $passed = $Matches[1]
        $stamp = Get-Date -Format "yyyy-MM-dd HH:mm"
        $line1 = "# CI Status (auto-generated, do not edit)"
        $line2 = ""
        $line3 = "> Updated by scripts/run_ci.ps1 / GitHub Actions. Pass count parsed from pytest output."
        $line4 = ""
        $line5 = "- Latest pass count: **$passed passed**"
        $line6 = "- Updated at: $stamp"
        Set-Content -Path "docs/ci-status.md" -Value @($line1, $line2, $line3, $line4, $line5, $line6) -Encoding UTF8
        Write-Host "Pass count written to docs/ci-status.md: $passed passed" -ForegroundColor Green
    }
    Remove-Item pytest.out -ErrorAction SilentlyContinue
}

Write-Host ""
if ($failed) {
    Write-Host "===== CI FAILED =====" -ForegroundColor Red
    exit 1
} else {
    Write-Host "===== CI ALL GREEN =====" -ForegroundColor Green
    exit 0
}
