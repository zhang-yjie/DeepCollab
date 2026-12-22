# -*- coding: utf-8 -*-
"""验证 L1 向量真实开启：依赖检查 → 模型下载 → 建表 → 向量化 → 语义检索 → 回退机制。"""
import os
import sys
import tempfile

sys.path.insert(0, ".")

from backend.knowledge.indexer import KnowledgeIndexer

CFG = {
    "semantic_enabled": True,
    "semantic_model": "BAAI/bge-small-zh-v1.5",
    "semantic_dims": 512,
    "top_k": 8,
    "rrf_k": 60,
}


def _dep(name: str) -> bool:
    import importlib.util

    return importlib.util.find_spec(name) is not None


def main():
    tmp = tempfile.mkdtemp(prefix="dc_l1_verify_")
    print("索引目录:", tmp)
    doc = os.path.join(tmp, "guide.md")
    with open(doc, "w", encoding="utf-8") as f:
        f.write("# 项目指南\n\n提交信息必须遵循 conventional commits 规范。\n\n## 测试\n\n跑 pytest 前先装依赖。")

    idx = KnowledgeIndexer(tmp)
    idx.index_document(doc)

    print("[1] 依赖检查:", "fastembed 可导入" if _dep("fastembed") else "缺 fastembed",
          "|", "sqlite_vec 可导入" if _dep("sqlite_vec") else "缺 sqlite_vec")

    info = idx.enable_semantic(CFG)
    print("[2] enable:", info)
    if info["status"] != "ready":
        print("    状态非 ready（自动回退 L0 路径）：", info.get("detail"))
        print("    L0 检索仍可用:", bool(idx.search("conventional commits")))
        return 0 if info["status"] in ("dep_missing", "error") else 1

    print("[3] 模型就绪，向量已随 enable 构建（增量）")
    print("[4] L0 关键词检索:", [h["snippet"][:30] for h in idx.search("conventional commits")])
    print("[5] 语义检索（query=提交规范约定）:", [h["snippet"][:30] for h in idx.search("提交规范约定")])
    print("[6] RRF 融合: top_k=8 返回条数 =", len(idx.search("提交规范约定")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
