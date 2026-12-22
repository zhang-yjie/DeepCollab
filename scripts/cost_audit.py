# -*- coding: utf-8 -*-
"""cost_audit.py — 第二批测试计划 #11：单成功任务成本口径（缺口 B1/P2）。

L4 统计：从 pipeline_state（成功/失败状态 + 成本/tokens 记账）按模式聚合：
- 单成功任务成本 = 成功任务总成本 ÷ 成功任务数（solo ≤ 协作成本 1/5 为参考验收线）
- 失败任务成本可单独导出（计入分母口径可控）
- tokens 按模式分桶（失败任务 token 计入分母可单独导出）

数据源（进程内 SQLite，不依赖 trace 开启）：
- pipeline_state.abort_reason：NULL = 成功；非空 = 失败（llm_error/user/budget...）
- pipeline_state.mode / cost_total / tokens_by_role / started_at

用法：
    python scripts/cost_audit.py                 # 读默认 backend/data/chat.db
    python scripts/cost_audit.py -p <db_path>    # 指定库
    python scripts/cost_audit.py --json          # 输出 JSON 报告（含失败成本明细）

退出码：0 = 正常；1 = 库不可读/无数据。
"""
import argparse
import json
import os
import sqlite3
import sys


def audit(db_path: str) -> dict:
    """聚合统计，返回报告 dict。"""
    from pathlib import Path

    
    
    conn = sqlite3.connect(f"{Path(db_path).resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT conv_id, mode, cost_total, tokens_by_role, abort_reason, started_at "
            "FROM pipeline_state"
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        return {"db": db_path, "tasks": 0, "modes": {}, "totals": {}}

    modes: dict[str, dict] = {}
    failed_detail = []
    for r in rows:
        mode = r["mode"] or "unknown"
        cost = float(r["cost_total"] or 0.0)
        tokens = 0
        try:
            tokens = sum(int(v or 0) for v in json.loads(r["tokens_by_role"] or "{}").values())
        except Exception:
            pass
        ok = not (r["abort_reason"] or "").strip()
        bucket = modes.setdefault(mode, {
            "tasks": 0, "success": 0, "failed": 0,
            "cost_total": 0.0, "cost_success": 0.0, "cost_failed": 0.0,
            "tokens_total": 0, "tokens_success": 0, "tokens_failed": 0,
        })
        bucket["tasks"] += 1
        bucket["cost_total"] += cost
        bucket["tokens_total"] += tokens
        if ok:
            bucket["success"] += 1
            bucket["cost_success"] += cost
            bucket["tokens_success"] += tokens
        else:
            bucket["failed"] += 1
            bucket["cost_failed"] += cost
            bucket["tokens_failed"] += tokens
            failed_detail.append({
                "conv_id": r["conv_id"], "mode": mode,
                "abort_reason": r["abort_reason"], "cost": round(cost, 4),
                "tokens": tokens,
            })

    report_modes = {}
    for mode, b in sorted(modes.items()):
        report_modes[mode] = {
            "tasks": b["tasks"],
            "success": b["success"],
            "failed": b["failed"],
            "cost_total_yuan": round(b["cost_total"], 4),
            "cost_success_yuan": round(b["cost_success"], 4),
            "cost_failed_yuan": round(b["cost_failed"], 4),
            
            "cost_per_success_yuan": round(b["cost_success"] / b["success"], 4) if b["success"] else None,
            "tokens_total": b["tokens_total"],
            "tokens_success": b["tokens_success"],
            "tokens_failed": b["tokens_failed"],
        }
    totals = {
        "tasks": sum(b["tasks"] for b in modes.values()),
        "success": sum(b["success"] for b in modes.values()),
        "failed": sum(b["failed"] for b in modes.values()),
        "cost_total_yuan": round(sum(b["cost_total"] for b in modes.values()), 4),
        "cost_success_yuan": round(sum(b["cost_success"] for b in modes.values()), 4),
        "cost_failed_yuan": round(sum(b["cost_failed"] for b in modes.values()), 4),
        "tokens_total": sum(b["tokens_total"] for b in modes.values()),
        "tokens_failed": sum(b["tokens_failed"] for b in modes.values()),
    }
    return {"db": db_path, "tasks": totals["tasks"], "modes": report_modes,
            "totals": totals, "failed_detail": failed_detail}


def _render(report: dict) -> str:
    lines = [f"任务成本审计（{report['db']}）", "=" * 60]
    lines.append(f"任务总数 {report['tasks']} | 成功 {report['totals']['success']} | 失败 {report['totals']['failed']}")
    lines.append(f"总成本 {report['totals']['cost_total_yuan']} CNY | 成功任务成本 {report['totals']['cost_success_yuan']} CNY "
                 f"| 失败任务成本 {report['totals']['cost_failed_yuan']} CNY（可单独导出）")
    lines.append(f"tokens 总消耗 {report['totals']['tokens_total']} | 失败任务 tokens {report['totals']['tokens_failed']}（计入分母可单独导出）")
    lines.append("")
    header = f"{'mode':<12}{'tasks':>5}{'ok':>5}{'fail':>5}{'cost/succ':>12}{'succ CNY':>12}{'fail CNY':>12}"
    lines.append(header)
    lines.append("-" * len(header))
    for mode, b in sorted(report["modes"].items()):
        lines.append(
            f"{mode:<12}{b['tasks']:>5}{b['success']:>5}{b['failed']:>5}"
            f"{('%.4f' % b['cost_per_success_yuan']) if b['cost_per_success_yuan'] is not None else '-':>12}"
            f"{b['cost_success_yuan']:>12.4f}{b['cost_failed_yuan']:>12.4f}"
        )
    lines.append("")
    lines.append("验收参考线（测试计划 #11）：solo 单成功成本 <= 协作成本 1/5（有数据后标定）")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="单成功任务成本口径统计（B1）")
    ap.add_argument("-p", "--path", default=None, help="SQLite 库路径（默认 backend/data/chat.db）")
    ap.add_argument("--json", action="store_true", help="输出 JSON 报告")
    args = ap.parse_args(argv)

    if args.path:
        db = args.path
    else:
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        db = os.path.join(repo_root, "backend", "data", "chat.db")
    if not os.path.exists(db):
        print(f"库不存在: {db}", file=sys.stderr)
        return 1
    try:
        report = audit(db)
    except Exception as e:
        print(f"审计失败: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(_render(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
