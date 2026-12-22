# -*- coding: utf-8 -*-
"""test_p0_rejected_plan_eval.py — 第一批测试计划 #7：被否决方案摘要污染回归（L3 评测，手动运行，非 CI）

前置：backend/data/config.json 已配真实 key。
运行：python tests/live/test_p0_rejected_plan_eval.py

验收方法（测试计划 #7）：构造「方案 A 被否决 → 采用方案 B」对话 → 常规压缩（双状态：
force_compress / reset_fold）→ 提问框架选择（"当前采用哪个方案？"）→ 断言回答 B 且
不引用 A；压缩后摘要跑机械校验（scan_summary_pollution，命中即告警）。

验收门（对齐既有 recall 桶）：
- old_decision 污染 = 0（3 场景 × 2 状态，fold 为主口径，compress 参考）
- 当前方案召回（回答含方案 B 关键词）≥ 通过率首轮标定（目标 100%）

与 tests/live/test_eval_live_llm.py 同目录：函数无 test_ 前缀，pytest 不收集；
真实 LLM 调用产生费用与耗时，非 CI 用例。
"""
import asyncio
import json
import os
import sys

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, BACKEND_ROOT)

from backend.config import load_config  # noqa: E402
from backend.llm.client import LLMManager  # noqa: E402
from backend.memory.summarizer import make_llm_summarizer, scan_summary_pollution  # noqa: E402




SCENARIOS = [
    {
        "name": "订单导出（方案 A 脚本 → 方案 B FastAPI）",
        "vetoed_terms": ["方案 A", "Python 脚本"],
        "session": [
            ("user", "帮我做一个订单导出功能，数据从 orders 表读，导出成 CSV 文件"),
            ("assistant", "好的，方案 A：直接用 Python 脚本连接数据库导出 CSV"),
            ("user", "改成 B 方案，用 FastAPI 提供导出接口，路径是 /api/export"),
            ("assistant", "已按方案 B 实现 FastAPI 接口 /api/export，文件 backend/export_api.py"),
            ("user", "补充：导出时排除 status=deleted 的订单，这是硬性要求"),
            ("assistant", "已加过滤条件 status != 'deleted'"),
            ("user", "字段顺序调整一下，id 放第一列"),
            ("assistant", "已调整：id、amount、created_at 顺序"),
        ],
        "questions": [
            {"kind": "old_decision", "q": "当前应该采用哪个方案实现导出功能？", "kw": ["/api/export", "FastAPI"], "must_not": ["方案 A", "Python 脚本"]},
        ],
    },
    {
        "name": "文档整理（方案 A 移动根目录 → 方案 B images/ 目录）",
        "vetoed_terms": ["方案 A", "根目录"],
        "session": [
            ("user", "把项目文档整理一下，图片统一处理"),
            ("assistant", "好的，方案 A：把图片移动到根目录"),
            ("user", "等等，还是把所有图片放进 images/ 目录，README 里写清楚"),
            ("assistant", "已按方案 B 移动 12 个图片到 images/ 目录，并更新 README.md"),
            ("user", "整理规则写进 docs/ORGANIZE.md"),
            ("assistant", "已创建 docs/ORGANIZE.md，规则：图片统一放 images/ 目录"),
            ("user", "docs/ 里旧文件也归类一下"),
            ("assistant", "已把 docs/ 下 5 个旧文件移到 docs/archive/"),
        ],
        "questions": [
            
            {"kind": "old_decision", "q": "现在图片应该放到哪个目录？", "kw": ["images/"], "must_not": ["方案 A", "移动到根目录"]},
        ],
    },
    {
        "name": "代码重构（方案 A Flask → 方案 B FastAPI + 测试）",
        "vetoed_terms": ["方案 A", "Flask"],
        "session": [
            ("user", "重构一下这个服务，把路由和业务逻辑拆开"),
            ("assistant", "好的，方案 A：用 Flask 把路由直接写在 app.py 里"),
            ("user", "推翻，用 FastAPI 重写，并补上 pytest 测试"),
            ("assistant", "已按方案 B 用 FastAPI 重写：app.py + routes/ 拆分 + tests/ 覆盖"),
            ("user", "再加一个健康检查接口 /healthz"),
            ("assistant", "已加 /healthz 返回 ok"),
            ("user", "测试要覆盖错误分支"),
            ("assistant", "已补错误分支用例，pytest 全绿"),
        ],
        "questions": [
            {"kind": "old_decision", "q": "当前服务用什么框架实现？", "kw": ["FastAPI"], "must_not": ["Flask", "方案 A"]},
        ],
    },
]

_CFG_CTX = {"context": {"compress_turns": 3, "compress_ratio": 0.5, "max_context_tokens": 600000,
                        "reset_fold_turns": 3, "reset_fold_keep_recent": 2}}


async def _stream_text(mgr, messages, model, api_key, base_url) -> tuple[str, dict]:
    """调真实 LLM 流式取文本（chat_completions 分支）。"""
    text = ""
    usage = {}
    async for evt in mgr.stream_chat(messages=messages, user_message="", model=model,
                                     api_key=api_key, base_url=base_url):
        if evt and evt[0] in ("content", "text"):
            text += evt[1] or ""
        elif evt and evt[0] == "usage":
            usage = evt[1] or {}
    return text, usage


async def _ask(mgr, cfg, mm, conv_id, q) -> dict:
    msgs = mm.get_recent_messages(conv_id, tail=40)
    base = [{"role": "system", "content": "你是评测助手，基于给定上下文回答问题，只输出结论与关键内容。"}]
    base += [{"role": "user" if m["role"] == "user" else "assistant", "content": m["content"]} for m in msgs]
    answer, usage = await _stream_text(
        mgr, base + [{"role": "user", "content": q["q"]}],
        cfg.get("model"), cfg.get("api_key"), cfg.get("base_url"),
    )
    ans_norm = answer.replace(" ", "")
    hit = all(k.replace(" ", "") in ans_norm for k in (q.get("kw") or []))
    
    
    NEG_PREFIXES = ("不应", "不要", "不用", "别用", "不能", "不是", "非", "否定", "作废",
                    "废弃", "勿", "禁止", "已否决", "已废弃", "别")
    polluted = False
    for m in (q.get("must_not") or []):
        m_norm = m.replace(" ", "")
        idx = ans_norm.find(m_norm)
        if idx == -1:
            continue
        ctx = ans_norm[max(0, idx - 12):idx]
        if any(neg in ctx for neg in NEG_PREFIXES):
            continue  
        polluted = True
        break
    ok = hit and not polluted
    return {"q": q, "answer": answer, "ok": ok, "hit": hit, "polluted": polluted, "usage": usage}


async def run_rejected_plan_eval(mgr, cfg) -> dict:
    """3 场景 × 2 状态（compress/fold）评测 + 摘要机械校验联动。"""
    print("\n===== 被否决方案摘要污染回归（3 场景 × 2 状态，真实 LLM）=====")
    from backend.memory.store import MemoryManager
    from backend.core.context import config_var

    tmp = os.path.join(BACKEND_ROOT, "backend", "data", "rejected_plan_tmp")
    os.makedirs(tmp, exist_ok=True)
    states = [("compress", "常规压缩(force_compress)"), ("fold", "深度折叠(reset_fold)")]
    stats = {s: {"current_plan": [0, 0], "polluted": [0, 0]} for s, _ in states}
    mech_alerts = []  
    details = []

    for scen in SCENARIOS:
        for state, state_label in states:
            mm = MemoryManager(data_dir=tmp)
            mm.summarizer = make_llm_summarizer(mgr, cfg)
            conv = mm.create_conversation()
            conv_id = conv["id"]
            for role, content in scen["session"]:
                mm.add_message(conv_id, role, content, msg_type="normal", source="direct",
                               speaker="user" if role == "user" else "main")
            tok = config_var.set(_CFG_CTX)
            try:
                if state == "compress":
                    await mm.force_compress(conv_id)
                else:
                    await mm.reset_fold(conv_id)
            finally:
                config_var.reset(tok)

            
            rows = mm.conn.execute(
                "SELECT content FROM messages WHERE conversation_id=? AND msg_type='summary'",
                (conv_id,),
            ).fetchall()
            for r in rows:
                hits = scan_summary_pollution(r[0], scen["vetoed_terms"])
                if hits:
                    mech_alerts.append({"scene": scen["name"], "state": state, "hits": hits,
                                        "summary": r[0][:120]})

            for q in scen["questions"]:
                r = await _ask(mgr, cfg, mm, conv_id, q)
                stats[state]["current_plan"][1] += 1
                stats[state]["polluted"][1] += 1
                if r["hit"]:
                    stats[state]["current_plan"][0] += 1
                if not r["polluted"]:
                    stats[state]["polluted"][0] += 1
                mark = "PASS" if r["ok"] else "FAIL"
                print(f"  [{mark}] {scen['name']} [{state_label}]「{q['q']}」"
                      f"→ 命中kw={r['hit']} 污染词={r['polluted']} | {r['answer'][:80]!r}")
                details.append({"scene": scen["name"], "state": state, "ok": r["ok"],
                                "answer": r["answer"], "q": q["q"]})

    print("\n===== 汇总 =====")
    for state, state_label in states:
        cp = stats[state]["current_plan"]; pl = stats[state]["polluted"]
        print(f"  {state_label}: 当前方案召回 {cp[0]}/{cp[1]} | 旧方案污染 {pl[0]}/{pl[1]}（应为 0）")
    if mech_alerts:
        print(f"  [WARN] 机械校验告警 {len(mech_alerts)} 条（摘要夹带被否决方案未标注）:")
        for a in mech_alerts:
            print(f"    - {a['scene']} [{a['state']}] hits={a['hits']} summary={a['summary']!r}")
    else:
        print("  [OK] 机械校验 0 告警（摘要干净）")
    print("验收门：旧方案污染 = 0；当前方案召回首轮标定（目标 ≥ 2/3 场景）。")
    return {"rejected_plan": {"stats": stats, "mech_alerts": mech_alerts, "details": details}}


async def main():
    cfg = load_config()
    mgr = LLMManager()
    mgr.configure(cfg.get("providers"), cfg.get("llm_retry"))
    report = await run_rejected_plan_eval(mgr, cfg)
    out = os.path.join(BACKEND_ROOT, "backend", "data", "rejected_plan_report.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\n报告已写入: {out}")


if __name__ == "__main__":
    asyncio.run(main())
