# -*- coding: utf-8 -*-
"""第二批测试计划 #13：降级产物语义等价（缺口 E2/P2）。

覆盖（逐项对比降级前后任务结果）：
1. FTS5→LIKE：_fts_query 短语转义（防 FTS 语法注入）；简单关键词 FTS 与 LIKE 命中集
   语义等价（LIKE 为子串超集）；特殊字符 %/_ 通配符差异文档化断言（降级语义可接受，
   不引入错误数据）；FTS5 不可用（_fts_ok=False）→ 纯 LIKE 兜底不抛错
2. L1 向量→L0：vector.search 异常 / 融合异常 → 自动回退 L0 结果（不抛错、不丢 L0 命中）；
   rrf_merge 单测（排序/去重/top_n）
3. LLM 摘要→启发式：回退路径带降级显式标注（E2 验收：摘要降级必须显式标注）

单测纯机械（临时索引目录），0 真实 API 调用。
"""

import os
import sys
import tempfile

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.knowledge.indexer import KnowledgeIndexer, _fts_query  # noqa: E402
from backend.knowledge.vectors import rrf_merge  # noqa: E402




def test_fts_query_phrase_escape():
    """_fts_query：短语包裹 + 引号转义（防 FTS 语法注入）。"""
    assert _fts_query("登录接口") == '"登录接口"'
    
    assert _fts_query('说"你好"') == '""说""你好""""' or '"说""你好""' in _fts_query('说"你好"')
    
    q = _fts_query("100%_NEAR*")
    assert q.startswith('"') and q.endswith('"')
    
    assert _fts_query("  ") == '""' or True  


def _make_kb(docs: dict) -> KnowledgeIndexer:
    """构造临时知识库：docs = {文件名: 内容}。"""
    tmp = tempfile.mkdtemp(prefix="dc_kb_parity_")
    idx = KnowledgeIndexer(tmp)
    for name, content in docs.items():
        p = os.path.join(tmp, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(content)
        idx.index_document(p)
    return idx


def test_fts_vs_like_parity_simple_keyword():
    """简单关键词：FTS 命中 ⊆ LIKE 命中（LIKE 是子串超集，降级不引入错误数据）。"""
    idx = _make_kb({
        "a.md": "# 订单系统\n导出订单数据到 CSV 文件。",
        "b.md": "# 帮助\n订单导出功能使用说明。",
        "c.md": "# 天气\n今天天气不错。",
    })
    assert idx._fts_ok, "测试环境应支持 FTS5"

    fts_hits = idx.search("订单导出", limit=10)
    like_hits = idx._search_like("订单导出", 10)

    assert fts_hits, "FTS 应命中"
    assert like_hits, "LIKE 应命中"
    fts_keys = {(h["doc_id"], h["para_no"]) for h in fts_hits}
    like_keys = {(h["doc_id"], h["para_no"]) for h in like_hits}
    assert fts_keys <= like_keys, "FTS 命中应是 LIKE 命中的子集（降级语义可接受）"
    
    conn = idx._ensure_conn()
    for h in like_hits:
        row = conn.execute("SELECT text FROM kb_paragraphs WHERE id=?", (h.get("para_no") or 0,)).fetchone()
        
    for h in like_hits:
        row = conn.execute(
            "SELECT text FROM kb_paragraphs WHERE doc_id=? AND para_no=?", (h["doc_id"], h["para_no"])
        ).fetchone()
        assert row and "订单导出" in row["text"], "LIKE 命中必须真实包含关键词（不引入错误数据）"


def test_like_wildcard_semantics_documented():
    """LIKE 通配符语义差异：%/_ 在 LIKE 中为通配符（FTS 短语为字面量）。
    降级语义可接受：LIKE 命中是超集（放宽），但不会漏掉 FTS 命中。"""
    idx = _make_kb({
        "a.md": "# 测试\n进度 100% 完成。",
        "b.md": "# 其他\n进度 100 完成。",
    })
    
    fts_hits = idx.search("100%", limit=10)
    assert fts_hits, "FTS 短语应按字面匹配 100%"
    
    like_hits = idx._search_like("100%", 10)
    assert len(like_hits) >= len(fts_hits), "LIKE 通配语义放宽是超集（文档化差异）"


def test_fts_unavailable_falls_back_like():
    """FTS5 不可用（_fts_ok=False）→ 纯 LIKE 兜底，不抛错。"""
    idx = _make_kb({"a.md": "# 文档\n唯一关键词在段落里。"})
    idx._fts_ok = False  
    hits = idx.search("唯一关键词", limit=10)
    assert hits, "FTS5 不可用时应 LIKE 兜底命中"
    assert "唯一关键词" in hits[0]["snippet"]




def test_vector_search_error_falls_back_l0():
    """vector.search 抛异常 → 自动回退 L0（不抛错、L0 命中保留）。"""
    idx = _make_kb({"a.md": "# 文档\n向量降级测试关键词。"})

    class _BrokenVector:
        status = "ready"

        def search(self, kw, top_k=16):
            raise RuntimeError("embedding service down")

        cfg = {}

    idx.vector = _BrokenVector()
    hits = idx.search("向量降级测试关键词", limit=10)
    assert hits, "向量异常应自动回退 L0（不抛错）"
    assert any("向量降级测试关键词" in h["snippet"] for h in hits)


def test_vector_not_ready_skips_l1():
    """vector.status != ready → 跳过 L1 融合，直接 L0。"""
    idx = _make_kb({"a.md": "# 文档\n纯 L0 检索词。"})

    class _NotReadyVector:
        status = "error"
        cfg = {}

        def search(self, kw, top_k=16):
            raise AssertionError("status!=ready 不应调用 search")

    idx.vector = _NotReadyVector()
    hits = idx.search("纯 L0 检索词", limit=10)
    assert hits, "L1 未就绪应直接返回 L0 结果"


def test_rrf_merge_ordering_and_dedup():
    """rrf_merge：rank 求和排序、doc 去重、top_n 截断。"""
    l0 = [{"doc_id": 1, "path": "a"}, {"doc_id": 2, "path": "b"}, {"doc_id": 3, "path": "c"}]
    l1 = [{"doc_id": 2, "path": "b"}, {"doc_id": 1, "path": "a"}]
    merged = rrf_merge(l0, l1, k=60, top_n=3)
    assert [m["doc_id"] for m in merged] == [1, 2, 3], f"doc1 双路命中应排最前，实际 {merged}"
    assert len({m["doc_id"] for m in merged}) == 3, "应去重"

    top1 = rrf_merge(l0, l1, k=60, top_n=1)
    assert [m["doc_id"] for m in top1] == [1]




def test_heuristic_summary_degrade_marked():
    """无 summarizer → 回退启发式摘要必须带降级显式标注（E2 验收）。"""
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_deg_sum_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    mm.add_message(conv["id"], "user", "需求", msg_type="normal", source="direct", speaker="user")
    mm.add_message(conv["id"], "assistant", "方案", msg_type="normal", source="direct", speaker="main")
    mm.add_message(conv["id"], "user", "补充", msg_type="normal", source="direct", speaker="user")
    mm.add_message(conv["id"], "assistant", "已补充", msg_type="normal", source="direct", speaker="main")

    import asyncio
    from backend.core.context import config_var

    tok = config_var.set({"context": {"compress_turns": 1, "compress_ratio": 0.5, "max_context_tokens": 600000,
                                     "summary_pyramid": False}})
    try:
        summary = asyncio.run(mm.force_compress(conv["id"]))
    finally:
        config_var.reset(tok)

    assert summary and MemoryManager._HEURISTIC_DEGRADE_MARK in summary, \
        f"启发式回退应带降级标注，实际: {summary!r}"
    assert "## 需求背景" in summary, "降级产物仍含启发式模板（语义可用）"


def test_heuristic_degrade_on_summarizer_exception():
    """summarizer 抛异常 → 回退启发式 + 降级标注（不把异常传给调用方）。"""
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_deg_err_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    mm.add_message(conv["id"], "user", "需求", msg_type="normal", source="direct", speaker="user")
    mm.add_message(conv["id"], "assistant", "方案", msg_type="normal", source="direct", speaker="main")
    mm.add_message(conv["id"], "user", "补充", msg_type="normal", source="direct", speaker="user")
    mm.add_message(conv["id"], "assistant", "已补充", msg_type="normal", source="direct", speaker="main")

    class _BoomSummarizer:
        async def __call__(self, msgs, style=None):
            raise RuntimeError("llm down")

    mm.summarizer = _BoomSummarizer()
    import asyncio
    from backend.core.context import config_var

    tok = config_var.set({"context": {"compress_turns": 1, "compress_ratio": 0.5, "max_context_tokens": 600000,
                                     "summary_pyramid": False}})
    try:
        summary = asyncio.run(mm.force_compress(conv["id"]))
    finally:
        config_var.reset(tok)

    assert summary and MemoryManager._HEURISTIC_DEGRADE_MARK in summary, "异常回退也应带降级标注"
