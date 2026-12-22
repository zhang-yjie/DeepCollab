"""knowledge/vectors.py — 可插拔 L1 向量（8-15，§5.5/§12#51）。

- sqlite-vec vec0 表（512 维 int8 量化，rowid=kb_paragraphs.id，metadata 存 doc_id/para_no）
- fastembed + BAAI/bge-small-zh-v1.5（**optional 依赖，默认关**：未开启/未安装时不
  import fastembed、不下载模型、不建向量表——零新增依赖）
- 开启流程：依赖检查 → 模型加载 → 建 vec0 表 → 段落向量化 → L0+L1 RRF 融合检索
  （top_k=8, rrf_k=60）；失败自动回退 L0，状态提示「向量未就绪」。

status 值：disabled（未启用）/ dep_missing（依赖缺失）/ ready（就绪）/ error（失败）。
"""

import json
import logging
import os
import sqlite3

logger = logging.getLogger(__name__)

STATUS_DISABLED = "disabled"
STATUS_DEP_MISSING = "dep_missing"
STATUS_READY = "ready"
STATUS_ERROR = "error"


def _deps_available() -> tuple[bool, str]:
    """依赖检查：fastembed + sqlite-vec 是否可导入（不实际 import fastembed）。"""
    import importlib.util

    if importlib.util.find_spec("fastembed") is None:
        return False, "fastembed 未安装（pip install fastembed，optional）"
    if importlib.util.find_spec("sqlite_vec") is None:
        return False, "sqlite_vec 未安装（optional，pip install sqlite-vec）"
    return True, ""


class VectorIndexL1:
    """L1 向量索引（optional）。构造轻量不加载任何 optional 依赖。"""

    def __init__(self, index_dir: str, cfg: dict | None = None):
        self.index_dir = index_dir or ""
        self.cfg = cfg or {}
        self.status = STATUS_DISABLED
        self.status_detail = ""
        self._model = None
        self._embed_fn = None

    

    def enable(self) -> dict:
        """尝试开启 L1：依赖检查 → 模型加载 → 建表。失败置 status 并自动回退 L0。"""
        if not self.index_dir:
            self.status = STATUS_ERROR
            self.status_detail = "索引目录未配置"
            return self.status_info()
        if not self.cfg.get("semantic_enabled", False):
            self.status = STATUS_DISABLED
            return self.status_info()
        ok, why = _deps_available()
        if not ok:
            self.status = STATUS_DEP_MISSING
            self.status_detail = why
            return self.status_info()
        try:
            
            from fastembed import TextEmbedding  # noqa: PLC0415

            model_name = self.cfg.get("semantic_model") or "BAAI/bge-small-zh-v1.5"
            self._model = TextEmbedding(model_name=model_name)
            self._embed_fn = self._model.embed
            self._ensure_vec_table()
            self.status = STATUS_READY
            self.status_detail = f"模型 {model_name} 就绪"
        except Exception as e:
            self.status = STATUS_ERROR
            self.status_detail = f"向量初始化失败（自动回退 L0）: {e}"
            logger.warning("knowledge L1: %s", self.status_detail)
        return self.status_info()

    def status_info(self) -> dict:
        return {
            "status": self.status,
            "detail": self.status_detail,
            "enabled": self.cfg.get("semantic_enabled", False),
            "model": self.cfg.get("semantic_model") or "",
        }

    def _vec_conn(self) -> sqlite3.Connection | None:
        """打开带 vec0 扩展的独立连接（sqlite-vec 扩展按连接加载）。"""
        if not self.index_dir:
            return None
        conn = sqlite3.connect(os.path.join(self.index_dir, "kb.db"))
        try:
            import sqlite_vec

            conn.enable_load_extension(True)
            sqlite_vec.load(conn)
        except Exception:
            conn.close()
            return None
        return conn

    def _ensure_vec_table(self) -> None:
        conn = self._vec_conn()
        if conn is None:
            raise RuntimeError("sqlite-vec 扩展加载失败")
        try:
            conn.execute(
                f"""CREATE VIRTUAL TABLE IF NOT EXISTS kb_vec0 USING vec0(
                    paragraph_id INTEGER PRIMARY KEY,
                    embedding float[{self.cfg.get('semantic_dims', 512)}]
                )"""
            )
            conn.commit()
        finally:
            conn.close()

    

    def build(self, paragraphs: list[dict]) -> int:
        """为段落批量向量化入库（增量：已存在 paragraph_id 跳过）。返回新增数。"""
        if self.status != STATUS_READY or not paragraphs or self._embed_fn is None:
            return 0
        conn = self._vec_conn()
        if conn is None:
            return 0
        added = 0
        try:
            existing = {r[0] for r in conn.execute("SELECT paragraph_id FROM kb_vec0").fetchall()}
            todo = [p for p in paragraphs if p["id"] not in existing]
            for p in todo:
                vectors = list(self._embed_fn([p["text"][:1000]]))
                if not vectors:
                    continue
                vec = vectors[0]
                conn.execute(
                    "INSERT OR REPLACE INTO kb_vec0 (paragraph_id, embedding) VALUES (?,?)",
                    (p["id"], _vec_to_json(vec, self.cfg.get("semantic_dims", 512))),
                )
                added += 1
            conn.commit()
        except Exception as e:
            logger.warning("knowledge L1 build 失败（自动回退 L0）: %s", e)
        finally:
            conn.close()
        return added

    def search(self, query: str, top_k: int = 8) -> list[dict]:
        """向量召回：返回 [{paragraph_id, distance}]。未就绪返回空（调用方回退 L0）。"""
        if self.status != STATUS_READY or self._embed_fn is None:
            return []
        conn = self._vec_conn()
        if conn is None:
            return []
        try:
            vectors = list(self._embed_fn([query[:1000]]))
            if not vectors:
                return []
            rows = conn.execute(
                "SELECT paragraph_id, distance FROM kb_vec0 WHERE embedding MATCH ? "
                "ORDER BY distance LIMIT ?",
                (_vec_to_json(vectors[0], self.cfg.get("semantic_dims", 512)), int(top_k)),
            ).fetchall()
            return [{"paragraph_id": r[0], "distance": r[1]} for r in rows]
        except Exception as e:
            logger.warning("knowledge L1 search 失败（自动回退 L0）: %s", e)
            return []
        finally:
            conn.close()


def _vec_to_list(vec, dims: int) -> list[float]:
    """向量对象 → float 列表（截断/补零到 dims，vec0 按 float 存储可容忍）。

    迭代 9 后续：fastembed 返回 numpy float32 数组，json.dumps 需原生 float（float32 不可序列化）。
    """
    try:
        out = [float(x) for x in vec]
    except Exception:
        out = []
    if len(out) > dims:
        out = out[:dims]
    while len(out) < dims:
        out.append(0.0)
    return out


def _vec_to_json(vec, dims: int) -> str:
    """向量 → JSON 数组字符串（vec0 的 MATCH/INSERT 参数格式；sqlite3 不支持直接绑定 list）。

    迭代 9 后续真实联调修复：此前 build/search 直接绑定 list →
    "Error binding parameter: type 'list' is not supported"，向量化静默失败（indexed=0）。
    """
    return json.dumps(_vec_to_list(vec, dims))


def rrf_merge(l0: list[dict], l1: list[dict], k: int = 60, top_n: int = 8) -> list[dict]:
    """L0+L1 RRF 融合（§5.5）：rank = Σ 1/(k + rank_i)，按 rank 降序取 top_n。

    l0/l1 元素须含共同键 doc_id（或 paragraph_id 可归一）；本实现按 doc_id 融合。
    """
    scores: dict = {}
    for lst in (l0, l1):
        for rank, item in enumerate(lst):
            key = item.get("doc_id") or item.get("path")
            if key is None:
                continue
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank + 1)
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:top_n]
    by_key = {}
    for item in list(l0) + list(l1):
        key = item.get("doc_id") or item.get("path")
        if key is not None and key not in by_key:
            by_key[key] = item
    return [by_key[key] for key, _ in ranked if key in by_key]
