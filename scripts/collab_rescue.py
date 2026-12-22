"""scripts/collab_rescue.py — 协作卡死工作包恢复工具（一次性/运维两用）。

用法（工作区根目录执行）：
  python scripts/collab_rescue.py            # 干跑：列出非终态 run 与 RUNNING 工作包
  python scripts/collab_rescue.py --apply    # 执行恢复：RUNNING → READY
  python scripts/collab_rescue.py --run-id Rxxx --apply

恢复走 scheduler.recover_work_package 正规路径（租约保护 + 技能实例重启 +
引擎命令 RUNNING→READY + bump_attempt），不做裸 SQL 状态改写。
建议先重启后端再执行（避免旧进程内存缓存与库内状态不一致）。
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)


def main() -> int:
    parser = argparse.ArgumentParser(description="协作卡死工作包恢复工具")
    parser.add_argument("--db", default=os.path.join(_ROOT, "backend", "data", "chat.db"))
    parser.add_argument("--run-id", default="", help="只处理指定 run（默认全部）")
    parser.add_argument("--apply", action="store_true", help="执行恢复（默认干跑）")
    args = parser.parse_args()

    if not os.path.exists(args.db):
        print(f"[rescue] 数据库不存在: {args.db}")
        return 2
    conn = sqlite3.connect(args.db, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")

    from backend.skill_engine.service import init_skill_service
    from backend.collaboration.service import get_collaboration_service, init_collaboration_service

    init_skill_service(conn=conn, conn_lock=None)
    init_collaboration_service(conn=conn, conn_lock=None, memory_store=None)
    svc = get_collaboration_service()

    runs = conn.execute(
        "SELECT run_id, conv_id, status FROM collaboration_runs ORDER BY updated_at DESC"
    ).fetchall()
    targets = []
    for run_id, conv_id, status in runs:
        if args.run_id and run_id != args.run_id:
            continue
        wps = conn.execute(
            "SELECT work_package_id, status FROM work_packages WHERE run_id=?",
            (run_id,)).fetchall()
        running = [w for w, s in wps if s == "RUNNING"]
        if running:
            targets.append((run_id, conv_id, status, running))

    if not targets:
        print("[rescue] 未发现 RUNNING 状态工作包，无需恢复。")
        return 0
    for run_id, conv_id, status, running in targets:
        print(f"[rescue] run={run_id} conv={conv_id} status={status} "
              f"RUNNING 工作包: {', '.join(running)}")
    if not args.apply:
        print("[rescue] 干跑结束（加 --apply 执行恢复）。")
        return 0

    failed = 0
    for run_id, _conv_id, _status, running in targets:
        for wp_id in running:
            r = svc.scheduler.recover_work_package(run_id, wp_id,
                                                   reason="manual_rescue")
            tag = "OK" if r.get("ok") else "FAIL"
            print(f"[rescue] {tag} run={run_id} wp={wp_id} "
                  f"{('-> ' + str(r.get('state'))) if r.get('ok') else (r.get('error') or '')}")
            if not r.get("ok"):
                failed += 1
    print(f"[rescue] 完成，失败 {failed} 项。请重启后端后继续协作。")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
