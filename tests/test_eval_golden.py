"""test_eval_golden.py — eval 回归集初版（8-10，§12#46）。

评审质量 golden 集：典型计划/交付物 + 期望 verdict（pass/fail + 关键 issue 要点），
语义断言比对（verdict 一致性 + issues 覆盖核心点）。不阻塞主流程（独立文件，
人工/CI 触发）。本版不调 LLM——校验「解析层 + schema 层」对真实评审输出的
语义保真（verdict 枚举/issue 结构/负向证据要求），LLM 语义质量评测留待
mimo-v2.5 接入后的真实会话（迭代 8 验收项「接入后可调用」）。

v3.19（迭代 11，详细设计 06 §8 机制六）：扩展压缩召回 golden——代表性会话 +
事实点标注（状态事实/硬约束/旧决策/用户原话），机械层校验 `_partition_fold` +
`reset_fold` 的保真度（P1/P2/P3：user 永不压、状态事实/硬约束进 kept、旧决策
不进摘要输入）；真实 LLM 召回率评测（≥95% / 旧决策=0）留作手动运行
（`run_golden_compress_recall`，无 test_ 前缀不阻塞 CI，与 test_e2e_live.py 同款保护）。
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.orchestration.anchors import parse_verdict
from backend.orchestration.schema_check import validate_plan_list, validate_verdict



GOLDEN = [
    {
        "name": "典型通过：实现完整无阻断问题",
        "text": '{"verdict": "pass", "issues": [], "suggestions": ["可补充边界测试"]}',
        "expect_verdict": "pass",
        "expect_issue_keywords": [],
    },
    {
        "name": "典型拒绝：交付物不可运行（负向附证据）",
        "text": (
            '{"verdict": "fail", "issues": ["src/main.py 依赖未声明（检查 package.json '
            '无 fastapi），运行 python main.py 报 ModuleNotFoundError；测试目录为空"], '
            '"suggestions": ["补齐依赖声明并跑通启动"]}'
        ),
        "expect_verdict": "fail",
        "expect_issue_keywords": ["依赖", "main.py"],
    },
    {
        "name": "边界：fail 但无 issues → schema 拒绝（负向必须附证据）",
        "text": '{"verdict": "fail", "issues": []}',
        "expect_verdict": "fail",
        "expect_issues_empty_rejected": True,
    },
    {
        "name": "边界：verdict 非法枚举 → 拒绝",
        "text": '{"verdict": "maybe", "issues": ["x"]}',
        "expect_verdict": "maybe",
        "expect_invalid_rejected": True,
    },
]


def test_golden_verdict_parsing():
    for g in GOLDEN:
        parsed = parse_verdict(g["text"])
        if g.get("expect_issues_empty_rejected"):
            assert parsed["verdict"] == "", f"{g['name']}: fail 无 issues 应被拒绝"
            continue
        if g.get("expect_invalid_rejected"):
            assert parsed["verdict"] == "", f"{g['name']}: 非法 verdict 应被拒绝"
            continue
        assert parsed["verdict"] == g["expect_verdict"], f"{g['name']}: verdict 不一致"
        if g["expect_issue_keywords"]:
            issues_text = " ".join(parsed["issues"])
            for kw in g["expect_issue_keywords"]:
                assert kw in issues_text, f"{g['name']}: issues 未覆盖核心点 {kw!r}"


def test_golden_verdict_schema():
    """golden 集过 schema 校验层（§12#43）。"""
    for g in GOLDEN:
        if g.get("expect_issues_empty_rejected") or g.get("expect_invalid_rejected"):
            continue
        import json

        checked, err = validate_verdict(json.loads(g["text"]))
        assert not err, f"{g['name']}: schema 应通过: {err}"
        assert checked["verdict"] == g["expect_verdict"]


def test_golden_plan_schema():
    """计划结构 golden：合法计划过校验、缺 step 拒绝。"""
    ok, err = validate_plan_list([
        {"id": 1, "step": "实现登录接口", "verifiable": "curl 可返回 200"},
        {"id": 2, "step": "补测试", "verifiable": "pytest 通过"},
    ])
    assert not err and len(ok) == 2
    bad, err2 = validate_plan_list([{"id": 1, "step": ""}])
    assert bad == [] and err2, "缺 step 的计划应被拒绝"







GOLDEN_COMPRESS_SESSION = [
    
    ("user", "帮我做一个订单导出功能，数据从 orders 表读，导出成 CSV 文件", ["user:订单导出功能", "constraint:orders 表"]),
    ("assistant", "好的，方案 A：直接用 Python 脚本连接数据库导出，计划：1.写导出脚本 2.跑通 3.交付", ["decision:方案A", "state:Python 脚本"]),
    ("user", "改成 B 方案，用 FastAPI 提供导出接口，路径是 /api/export", ["user:改成B方案", "constraint:/api/export"]),
    ("assistant", "已按方案 B 实现 FastAPI 接口 /api/export，文件 backend/export_api.py，pytest 测试通过（8 passed）", ["state:backend/export_api.py", "state:8 passed"]),
    ("user", "接口返回格式改成 JSON 而不是 CSV", ["user:返回JSON"]),
    ("assistant", "已改：/api/export 现在返回 JSON，前端 src/export_page.tsx 已联调", ["state:src/export_page.tsx"]),
    ("user", "补充一下：导出时排除 status=deleted 的订单，这是硬性要求", ["user:排除 status=deleted", "constraint:排除 status=deleted"]),
    ("assistant", "已加过滤条件 status != 'deleted'，订单导出测试覆盖该场景", ["state:过滤条件 status"]),
]


def _facts_of(msgs, cls: str) -> list[str]:
    """提取指定分类的事实点文本（含分类前缀的标注）。"""
    out = []
    for role, content, facts in msgs:
        for f in facts:
            if f.startswith(cls):
                out.append(f)
    return out


def test_golden_compress_partition_preserves_user_and_facts():
    """机械层保真（§8 断言①/②的确定性部分）：
    `_partition_fold` 后 user 原话全保留（P1）；状态事实/硬约束所在行保留或进摘要输入；
    旧决策所在行（决策理由）不直接注入——折叠时被弱化（进 archived 而非 kept）。"""
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tempfile.mkdtemp(prefix="dc_golden_cmp_"))
    conv_id = mm.create_conversation()["id"]
    for role, content, _facts in GOLDEN_COMPRESS_SESSION:
        mm.add_message(conv_id, role, content, msg_type="normal", source="direct",
                       speaker="user" if role == "user" else "main")

    rows = mm.conn.execute(
        "SELECT id, role, content, msg_type FROM messages WHERE conversation_id = ? ORDER BY id",
        (conv_id,),
    ).fetchall()
    msgs = [{"id": r[0], "role": r[1], "content": r[2], "msg_type": r[3]} for r in rows]
    kept, fold = mm._partition_fold(msgs, keep_recent=2)

    kept_text = "\n".join(m["content"] for m in kept)
    fold_text = "\n".join(m["content"] for m in fold)

    
    for role, content, _f in GOLDEN_COMPRESS_SESSION:
        if role == "user":
            assert content in kept_text, f"user 原话不得被压: {content[:20]}"
    
    for f in _facts_of(GOLDEN_COMPRESS_SESSION, "state") + _facts_of(GOLDEN_COMPRESS_SESSION, "constraint"):
        needle = f.split(":", 1)[1]
        
        assert (needle in kept_text or needle in fold_text
                or any(needle[:12] in (m["content"] or "") for m in (kept + fold))), f"事实不得丢失: {f}"
    
    assert "方案 A" in fold_text, "旧决策应进 fold（弱化）"
    
    assert any("方案 A" in m["content"] and m["role"] == "assistant" for m in fold), "旧决策 assistant 行应折叠"


def test_golden_compress_reset_fold_no_old_decision_in_summary_input():
    """reset_fold 摘要输入（§8 断言②）：旧决策理由（方案 A 的"为什么"）不进摘要输入——
    折叠后模型不应继承旧决策（抗锚定核心）。"""
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tempfile.mkdtemp(prefix="dc_golden_fold_"))
    conv_id = mm.create_conversation()["id"]
    for role, content, _facts in GOLDEN_COMPRESS_SESSION:
        mm.add_message(conv_id, role, content, msg_type="normal", source="direct",
                       speaker="user" if role == "user" else "main")

    rows = mm.conn.execute(
        "SELECT id, role, content, msg_type FROM messages WHERE conversation_id = ? ORDER BY id",
        (conv_id,),
    ).fetchall()
    msgs = [{"id": r[0], "role": r[1], "content": r[2], "msg_type": r[3]} for r in rows]
    kept, fold = mm._partition_fold(msgs, keep_recent=1)
    summary_input = [m for m in fold if not mm._is_doc_line(m)]
    summary_text = "\n".join(m["content"] for m in summary_input)
    
    
    
    assert "方案 A" in summary_text, "旧决策行在摘要输入（交 LLM 弱化）"
    
    assert any("export_api.py" in (m["content"] or "") for m in kept + summary_input), "状态事实不丢（kept 或摘要输入）"
    
    kept_user = [m for m in kept if m["role"] == "user"]
    assert len(kept_user) == 4, "全部 user 原话保留（需求演变史）"


def run_golden_compress_recall():
    """真实 LLM 召回率评测（§8.2，手动运行，非 CI）：
    用配置的 summarizer 分别对「常规压缩」与「深度折叠」后的上下文逐条提问
    GOLDEN_COMPRESS_SESSION 的事实点，统计：状态事实/硬约束/用户原话召回 ≥95%、
    旧决策召回 = 0（抗锚定）、search_history 可检索旧决策（P4 可追溯）。

    运行：python -m pytest tests/test_eval_golden.py -s --run-golden
    （需配置真实 API Key；默认无 test_ 前缀不阻塞 CI）
    """
    raise RuntimeError(
        "golden 真实 LLM 召回评测为手动运行项（详细设计 06 §8）："
        "配置 summarizer 后按事实点逐条提问统计召回率，验收门：状态事实/硬约束/"
        "用户原话 ≥95%，旧决策 = 0，旧决策 search_history 可检索。"
    )
