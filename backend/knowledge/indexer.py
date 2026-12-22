"""knowledge/indexer.py — 知识库索引 L0（8-14，§5.5/§12#50）。

纯机械 0 token：扫描文档（md/txt）→ 标题/章节结构/摘要/哈希 → SQLite 索引 +
FTS5 全文倒排（段落粒度）。检索入口 = search_knowledge_base 工具
（knowledge_search_tool.py，与 search_history 同检索体系）。

L1 向量（8-15）在本模块之上叠加：vec0 表 + fastembed（optional，默认关），
开启后 L0+L1 RRF 融合；失败自动回退 L0。
"""

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time

logger = logging.getLogger(__name__)

TITLE_RE = re.compile(r"^(#{1,6})\s+(.+)$")
TEXT_EXTS = (".md", ".txt", ".rst")


class KnowledgeIndexer:
    """知识库 L0 索引器。索引库独立于 MemoryManager（data_dir/kb/kb.db）。"""

    def __init__(self, index_dir: str = ""):
        self.index_dir = index_dir or ""
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._fts_ok = True
        self.vector: "VectorIndexL1 | None" = None  
        if index_dir:
            self._ensure_conn()

    

    def enable_semantic(self, cfg: dict | None = None) -> dict:
        """开启 L1 语义检索（依赖检查/模型加载/建表）；失败自动回退 L0。

        开启后为现有段落建向量（增量），此后 search 走 L0+L1 RRF 融合。
        """
        from backend.knowledge.vectors import VectorIndexL1

        if self.vector is None:
            self.vector = VectorIndexL1(self.index_dir, cfg or {})
        info = self.vector.enable()
        if self.vector.status == "ready":
            try:
                conn = self._ensure_conn()
                if conn is not None:
                    paras = [
                        {"id": r["id"], "text": r["text"]}
                        for r in conn.execute(
                            "SELECT id, text FROM kb_paragraphs ORDER BY id LIMIT 20000"
                        ).fetchall()
                    ]
                    added = self.vector.build(paras)
                    info["indexed_paragraphs"] = added
            except Exception as e:
                info["indexed_paragraphs"] = 0
                info["detail"] = f"{info.get('detail', '')}；段落向量化失败: {e}"
        return info

    def _ensure_conn(self) -> sqlite3.Connection | None:
        if not self.index_dir:
            return None
        if self._conn is None:
            os.makedirs(self.index_dir, exist_ok=True)
            self._conn = sqlite3.connect(os.path.join(self.index_dir, "kb.db"), check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._init_schema()
        return self._conn

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS kb_documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL DEFAULT '',
                    sections TEXT NOT NULL DEFAULT '[]',
                    hash TEXT NOT NULL DEFAULT '',
                    updated_at INTEGER NOT NULL DEFAULT 0
                )"""
            )
            self._conn.execute(
                """CREATE TABLE IF NOT EXISTS kb_paragraphs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_id INTEGER NOT NULL,
                    para_no INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    FOREIGN KEY (doc_id) REFERENCES kb_documents(id)
                )"""
            )
            try:
                self._conn.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS kb_para_fts USING fts5(text, content='')"
                )
            except sqlite3.OperationalError:
                
                logger.warning("knowledge: FTS5 不可用，检索降级为 LIKE 扫描")
                self._fts_ok = False
            else:
                self._fts_ok = True
            self._conn.commit()

    

    def _doc_hash(self, text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _parse_doc(text: str) -> tuple[str, list, list[str]]:
        """解析 md/txt → (标题, 章节结构[{"level","title"}], 段落列表)。"""
        title = ""
        sections: list[dict] = []
        paras: list[str] = []
        cur: list[str] = []
        for line in text.splitlines():
            m = TITLE_RE.match(line.strip())
            if m:
                if not title and m.group(1) == "#":
                    title = m.group(2).strip()
                sections.append({"level": len(m.group(1)), "title": m.group(2).strip()})
            if line.strip():
                cur.append(line.strip())
            else:
                if cur:
                    paras.append("\n".join(cur))
                    cur = []
        if cur:
            paras.append("\n".join(cur))
        return title, sections, paras

    def index_document(self, path: str) -> dict:
        """索引单个文档（增量：哈希未变跳过）。返回 {indexed, changed, path, title}。"""
        conn = self._ensure_conn()
        if conn is None:
            return {"indexed": False, "changed": False, "path": path, "title": "", "error": "索引目录未配置"}
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError as e:
            return {"indexed": False, "changed": False, "path": path, "title": "", "error": str(e)}
        title, sections, paras = self._parse_doc(text)
        digest = self._doc_hash(text)
        summary = (paras[0] if paras else title or path)[:500]
        abs_path = os.path.abspath(path)
        with self._lock:
            row = conn.execute(
                "SELECT id, hash FROM kb_documents WHERE path = ?", (abs_path,)
            ).fetchone()
            if row and row["hash"] == digest:
                return {"indexed": True, "changed": False, "path": abs_path, "title": title}
            if row:
                conn.execute("DELETE FROM kb_documents WHERE id = ?", (row["id"],))
            cur = conn.execute(
                "INSERT INTO kb_documents (path, title, summary, sections, hash, updated_at) VALUES (?,?,?,?,?,?)",
                (abs_path, title, summary, json.dumps(sections, ensure_ascii=False), digest, int(time.time())),
            )
            doc_id = cur.lastrowid
            for no, para in enumerate(paras):
                if not para.strip():
                    continue
                conn.execute(
                    "INSERT INTO kb_paragraphs (doc_id, para_no, text) VALUES (?,?,?)",
                    (doc_id, no, para[:20000]),
                )
                if self._fts_ok:
                    conn.execute(
                        "INSERT INTO kb_para_fts (rowid, text) VALUES (?,?)",
                        (conn.execute("SELECT last_insert_rowid()").fetchone()[0], para[:20000]),
                    )
            conn.commit()
        return {"indexed": True, "changed": True, "path": abs_path, "title": title, "paragraphs": len(paras)}

    def index_directory(self, root: str) -> dict:
        """递归索引目录下 md/txt 文档。返回统计。"""
        if not os.path.isdir(root):
            return {"scanned": 0, "indexed": 0, "changed": 0}
        scanned = indexed = changed = 0
        for dirpath, _dirs, files in os.walk(root):
            for fname in sorted(files):
                if not fname.lower().endswith(TEXT_EXTS):
                    continue
                scanned += 1
                r = self.index_document(os.path.join(dirpath, fname))
                indexed += 1
                changed += 1 if r.get("changed") else 0
        return {"scanned": scanned, "indexed": indexed, "changed": changed}

    

    def search(self, keyword: str, limit: int = 8) -> list[dict]:
        """关键词检索（段落粒度）：FTS5 命中优先，降级 LIKE。

        返回 [{doc_id, path, title, para_no, snippet}]，按 FTS 相关度排序。
        """
        conn = self._ensure_conn()
        if conn is None or not keyword or not keyword.strip():
            return []
        kw = keyword.strip()
        limit = max(1, min(int(limit), 50))
        hits: list[dict] = []
        try:
            if self._fts_ok:
                rows = conn.execute(
                    """SELECT p.doc_id, d.path, d.title, p.para_no, p.text, bm25(kb_para_fts) AS rank
                       FROM kb_para_fts JOIN kb_paragraphs p ON kb_para_fts.rowid = p.id
                       JOIN kb_documents d ON p.doc_id = d.id
                       WHERE kb_para_fts MATCH ? ORDER BY rank LIMIT ?""",
                    (_fts_query(kw), limit * 5),
                ).fetchall()
                for r in rows:
                    hits.append(_hit_dict(r))
        except sqlite3.OperationalError:
            hits = []
        if len(hits) < limit:
            hits += self._search_like(kw, limit - len(hits))
        
        seen = set()
        deduped = []
        for h in hits:
            key = (h.get("doc_id"), h.get("para_no"))
            if key in seen:
                continue
            seen.add(key)
            deduped.append(h)
        hits = deduped[:limit]
        
        if self.vector is not None and self.vector.status == "ready":
            try:
                from backend.knowledge.vectors import rrf_merge

                vec_hits = self.vector.search(kw, top_k=limit * 2)
                if vec_hits:
                    pid_map = {r["id"]: (r["doc_id"], r["path"], r["title"], r["para_no"], r["text"])
                               for r in conn.execute(
                                   "SELECT p.id, p.doc_id, d.path, d.title, p.para_no, p.text FROM kb_paragraphs p "
                                   "JOIN kb_documents d ON d.id = p.doc_id"
                               ).fetchall()}
                    l1_ranked = []
                    for v in vec_hits:
                        pid = v["paragraph_id"]
                        if pid in pid_map:
                            doc_id, path, title, para_no, text = pid_map[pid]
                            l1_ranked.append({
                                "doc_id": doc_id, "path": path, "title": title,
                                "para_no": para_no, "snippet": text[:300] + ("…" if len(text) > 300 else ""),
                            })
                    if l1_ranked:
                        hits = rrf_merge(hits, l1_ranked, k=int((self.vector.cfg or {}).get("rrf_k", 60)), top_n=limit)
            except Exception as e:
                logger.warning("knowledge L1 融合失败（自动回退 L0）: %s", e)
        return hits

    def _search_like(self, kw: str, limit: int) -> list[dict]:
        """FTS5 不可用/未命中时的段落 LIKE 兜底检索。"""
        conn = self._ensure_conn()
        if conn is None or limit <= 0:
            return []
        rows = conn.execute(
            """SELECT p.doc_id, d.path, d.title, p.para_no, p.text
               FROM kb_paragraphs p JOIN kb_documents d ON p.doc_id = d.id
               WHERE p.text LIKE ? ORDER BY p.doc_id, p.para_no LIMIT ?""",
            (f"%{kw}%", limit),
        ).fetchall()
        return [_hit_dict(r) for r in rows]

    def count_documents(self) -> int:
        """已索引文档数（设置面板知识库状态展示用）。"""
        conn = self._ensure_conn()
        if conn is None:
            return 0
        try:
            row = conn.execute("SELECT COUNT(*) FROM kb_documents").fetchone()
            return int(row[0] or 0) if row else 0
        except Exception:
            return 0

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None


def _fts_query(kw: str) -> str:
    """FTS5 查询串：对关键词做短语转义（防 FTS 语法注入），退化为子串匹配。"""
    q = kw.replace('"', '""')
    return f'"{q}"'


def _hit_dict(r: sqlite3.Row) -> dict:
    text = r["text"] if isinstance(r, sqlite3.Row) else r[4]
    return {
        "doc_id": r["doc_id"] if isinstance(r, sqlite3.Row) else r[0],
        "path": r["path"] if isinstance(r, sqlite3.Row) else r[1],
        "title": r["title"] if isinstance(r, sqlite3.Row) else r[2],
        "para_no": r["para_no"] if isinstance(r, sqlite3.Row) else r[3],
        "snippet": text[:300] + ("…" if len(text) > 300 else ""),
    }
