"""开发环节测试策略执行器：金标集 + 受影响用例，全部保留（用户拍板，2026-08-14）。

策略（与生产环节共用同一执行核心，不依赖 AI 记忆）：
- 不跑全量；每次改动验证 = 金标集（tests/evolve_core/，永久）+ 受影响用例。
- 所有测试用例（金标集、既有用例、新增用例）全部永久保留在仓库，不做自动删除。
- 执行核心 = backend/evolution/code_evolve.run_verification（与生产进化管线
  run_evolve_pipeline 的 run_golden_tests 共用同一套 pytest 解析逻辑）。

用法：
    python scripts/run_golden_cycle.py                 # 仅金标集
    python scripts/run_golden_cycle.py tests/test_xxx.py [tests/test_yyy.py ...]

退出码：0 = 全部通过；1 = 有失败。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main() -> int:
    extra = [a for a in sys.argv[1:] if a.strip() and not a.startswith("-")]
    if not extra:
        print("用法: python scripts/run_golden_cycle.py [测试用例文件...]（不传 = 仅金标集）")

    from backend.evolution.code_evolve import run_verification

    print(f"===== 验证：金标集 tests/evolve_core/ + 用例 {extra or '(无)'} =====")
    result = run_verification(extra or None)
    if result.get("output"):
        print(result["output"])
    for e in result.get("errors") or []:
        print("ERROR:", e)

    failed = result.get("failed", 0) > 0 or result.get("returncode", 0) != 0
    if failed:
        print(f"===== 失败：{result.get('failed', 0)}/{result.get('total', 0)} failed =====")
        return 1

    print(f"===== 全部通过：{result.get('passed', 0)}/{result.get('total', 0)} passed =====")
    return 0


if __name__ == "__main__":
    sys.exit(main())
