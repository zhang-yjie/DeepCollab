# AGENTS.md — 文件操作硬性规则（人/代理共同遵守）

> 背景：四类历史事故（批量替换乱码 / 误替换 / 误删 / 误覆盖），本文为可直接执行的操作规则。

## 1. 批量文本替换

1. 批量文本替换**禁止** PowerShell `Get-Content`/`Set-Content`/重定向等原生读写（Windows 默认 GBK 会破坏 UTF-8 源码），一律用 `python scripts/utf8_replace.py`（或编辑工具 edit_file/multi_edit 单点精确替换）。
2. `utf8_replace.py` 默认 dry-run 只预览，确认后加 `--yes` 才写入；匹配 >1 处需 `--all`；改动 ≥10 行且 >30% 需 `--all --yes` 双确认；目标文件本身含未配对括号/示例文字等合法场景加 `--skip-paircheck` 显式豁免。
3. 校验不通过（退出码非 0）视为操作失败，**不得绕过**；`--force` 仅用于确认覆盖 git 未提交改动（已跟踪文件）或删除它们。

## 2. 文件删除

4. 删除文件一律用 `python scripts/safe_delete.py`（自动备份到 `<目录>/.trash/`，可恢复）；被 git 跟踪且有未提交改动的文件默认拒绝，确认后加 `--force`。
5. 禁止用 `git checkout -- <file>` 来"恢复"文件——它会连同未提交改动一起丢弃；先备份或确认改动可丢。

## 3. 验收与回归

6. 门禁脚本改动后必须重跑 `python scripts/guard_demo_tmp.py`（T1~T12 全矩阵，15 项用例全过才可提交）。

## 4. 测试策略（用户拍板 2026-08-11：金标集 + 新增用例，测完即删）

7. 每次改动验证**不跑全量测试**：只跑金标集 `tests/evolve_core/`（永久保留）+ 本次新增用例 + 受影响的既有用例。
8. 统一执行入口：`python scripts/run_golden_cycle.py <新增用例文件...>`——自动跑「金标集+新增用例」，全部通过后自动用 `safe_delete.py` 删除新增用例（备份 `tests/.trash/` 可恢复）；退出码 0=全绿（用例已删）、1=失败（用例保留供排查）。执行核心与生产进化管线共用 `backend/evolution/code_evolve.run_verification`（同一 pytest 解析逻辑，不依赖 AI 记忆）。
9. 新增用例验证通过后**无需删除**（以便供后续测试使用）；既有用例因行为变更做的适配修改保留（属既有用例修复）。
10. 测试数据隔离：用例用 `tempfile.mkdtemp()` + `SUPERGUY_DATA_DIR` 隔离到系统 `%TEMP%\dc_*`，`backend/data` 零污染；`mkdtemp` 不自动删除，残留目录可清理（`Get-ChildItem $env:TEMP -Directory -Filter "dc_*" | Remove-Item -Recurse -Force`）。
