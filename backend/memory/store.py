import asyncio
import ast
import functools
import hashlib
import os
import re
import json
import logging
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timezone

from backend.config import get_data_dir, get_uploads_dir
from backend.core.context import config_var
from backend.core.injected_blocks import strip_injected_blocks


logger = logging.getLogger(__name__)


def _remove_conv_uploads(conv_id: str) -> bool:
    if not conv_id or conv_id in (".", "..") or os.path.basename(conv_id) != conv_id:
        return False
    root = os.path.realpath(get_uploads_dir())
    target = os.path.realpath(os.path.join(root, conv_id))
    if os.path.dirname(target) != root or not os.path.isdir(target):
        return False
    import shutil

    shutil.rmtree(target, ignore_errors=True)
    return True


def _norm_ws(path: str) -> str:
    """工作目录归一化（用于重复判定）：统一盘符大小写、分隔符、..、符号链接/junction。

    仅用于比较，落库仍存 os.path.abspath 原值。
    """
    return os.path.normcase(os.path.realpath(os.path.abspath(path or "")))


def _parse_iso_dt(value):
    """ISO 时间串（可带时区偏移）→ aware datetime；空/非法 → None。

    检索时间过滤用（v3.87 按时间检索）：messages.created_at 统一写
    datetime.now(timezone.utc).isoformat()，无时区后缀的异常数据按 UTC 处理。
    """
    s = str(value or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)





AUTO_COMPRESS_RATIO = 0.6
DEFAULT_COMPRESS_TURNS = 9
DEFAULT_MAX_CONTEXT_TOKENS = 600000  
MIN_COMPRESS_MESSAGES = 8  
DEFAULT_RESET_FOLD_TURNS = 3      
DEFAULT_RESET_FOLD_KEEP_RECENT = 2  
DEFAULT_COMPRESS_PAUSE_LIMIT = 2  


def _context_compress_cfg(cfg: dict | None = None) -> tuple[int, float, int]:
    """读取自动压缩三参数 (compress_turns, compress_ratio, max_context_tokens)。

    缺失/非法值回退默认；compress_ratio 兼容旧键 compression_ratio（旧 config.json 平滑迁移）。
    """
    ctx = (cfg or {}).get("context") or {}
    turns = ctx.get("compress_turns", DEFAULT_COMPRESS_TURNS)
    if not isinstance(turns, int) or isinstance(turns, bool) or turns < 1:
        turns = DEFAULT_COMPRESS_TURNS
    ratio = ctx.get("compress_ratio", ctx.get("compression_ratio", AUTO_COMPRESS_RATIO))
    try:
        ratio = float(ratio)
    except (TypeError, ValueError):
        ratio = AUTO_COMPRESS_RATIO
    if ratio <= 0 or ratio >= 1:
        ratio = AUTO_COMPRESS_RATIO
    max_tokens = ctx.get("max_context_tokens", DEFAULT_MAX_CONTEXT_TOKENS)
    if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or max_tokens < 1000:
        max_tokens = DEFAULT_MAX_CONTEXT_TOKENS
    return turns, ratio, max_tokens





DEFAULT_FOLD_INDEX = True
DEFAULT_FOLD_INDEX_MAX_TAGS = 10
DEFAULT_FOLD_INDEX_MAX_SECTIONS = 8


def _fold_index_cfg(cfg: dict | None = None) -> tuple[bool, int, int]:
    """读取折叠索引三参数 (fold_index, fold_index_max_tags, fold_index_max_sections)。

    缺失/非法值回退默认（与 _context_compress_cfg 同容错模式）。
    """
    ctx = (cfg or {}).get("context") or {}
    enabled = ctx.get("fold_index", DEFAULT_FOLD_INDEX)
    if not isinstance(enabled, bool):
        enabled = DEFAULT_FOLD_INDEX
    max_tags = ctx.get("fold_index_max_tags", DEFAULT_FOLD_INDEX_MAX_TAGS)
    if not isinstance(max_tags, int) or isinstance(max_tags, bool) or max_tags < 1:
        max_tags = DEFAULT_FOLD_INDEX_MAX_TAGS
    max_sections = ctx.get("fold_index_max_sections", DEFAULT_FOLD_INDEX_MAX_SECTIONS)
    if not isinstance(max_sections, int) or isinstance(max_sections, bool) or max_sections < 1:
        max_sections = DEFAULT_FOLD_INDEX_MAX_SECTIONS
    return enabled, max_tags, max_sections



DEFAULT_KEEP_RECENT_TURNS = 6       
DEFAULT_COMPRESS_STRIDE = 6         
DEFAULT_COMPRESS_SAFE_RATIO = 0.4   
DEFAULT_PYRAMID_MERGE_FACTOR = 4    
DEFAULT_USER_INPUT_LIMIT = 3000     
DEFAULT_SUMMARY_PYRAMID = True      


def _pyramid_cfg(cfg: dict | None = None) -> tuple[bool, int, int, float, int]:
    """读取层级摘要五参数 (summary_pyramid, keep_recent_turns, compress_stride,
    compress_safe_ratio, pyramid_merge_factor)。缺失/非法值回退默认。
    """
    ctx = (cfg or {}).get("context") or {}
    enabled = ctx.get("summary_pyramid", DEFAULT_SUMMARY_PYRAMID)
    if not isinstance(enabled, bool):
        enabled = DEFAULT_SUMMARY_PYRAMID
    keep_recent = ctx.get("keep_recent_turns", DEFAULT_KEEP_RECENT_TURNS)
    if not isinstance(keep_recent, int) or isinstance(keep_recent, bool) or keep_recent < 1:
        keep_recent = DEFAULT_KEEP_RECENT_TURNS
    stride = ctx.get("compress_stride", DEFAULT_COMPRESS_STRIDE)
    if not isinstance(stride, int) or isinstance(stride, bool) or stride < 1:
        stride = DEFAULT_COMPRESS_STRIDE
    safe_ratio = ctx.get("compress_safe_ratio", DEFAULT_COMPRESS_SAFE_RATIO)
    try:
        safe_ratio = float(safe_ratio)
    except (TypeError, ValueError):
        safe_ratio = DEFAULT_COMPRESS_SAFE_RATIO
    if safe_ratio <= 0 or safe_ratio >= 1:
        safe_ratio = DEFAULT_COMPRESS_SAFE_RATIO
    merge_factor = ctx.get("pyramid_merge_factor", DEFAULT_PYRAMID_MERGE_FACTOR)
    if not isinstance(merge_factor, int) or isinstance(merge_factor, bool) or merge_factor < 2:
        merge_factor = DEFAULT_PYRAMID_MERGE_FACTOR
    return enabled, keep_recent, stride, safe_ratio, merge_factor








_SUMMARY_META_SEP = "\n\n"


FACT_KINDS = ("convention", "preference", "decision", "constraint", "fact", "todo")


def _safe_int(v, default: int = 0) -> int:
    """元数据字段安全取整（损坏/非数字 → default，防单字段异常阻断压缩/合并）。"""
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return default


def _pack_summary_meta(text: str, meta: dict | None) -> str:
    """摘要文本 + JSON 元数据 → content。meta 为空时原样返回（纯文本）。"""
    text = (text or "").strip()
    if not meta:
        return text
    return f"{text}{_SUMMARY_META_SEP}{json.dumps(meta, ensure_ascii=False, separators=(',', ':'))}"


def _unpack_summary_meta(content: str) -> tuple[str, dict | None]:
    """content → (摘要文本, 元数据 dict|None)。尾部 JSON 解析失败 → 纯文本（存量锚点）。"""
    if not content:
        return "", None
    idx = content.rfind(f'{_SUMMARY_META_SEP}{{"level"')
    if idx == -1:
        return content, None
    head, tail = content[:idx], content[idx + len(_SUMMARY_META_SEP):].strip()
    try:
        meta = json.loads(tail)
    except (ValueError, TypeError):
        return content, None
    if isinstance(meta, dict) and "level" in meta:
        return head, meta
    return content, None


def _estimate_tokens(text: str) -> int:
    """token 粗估（v3.80 校准：UTF-8 字节 / 4，对齐 codex 口径）。

    旧版（中文×1.0 + 英文/4，整体×1.8）严重低估代码/JSON/结构化内容——单次输入熔断
    （llm.max_input_tokens）据此判定不超限、上下文压缩触发线（max_context_tokens×ratio）
    永远达不到，实际 input 滚到百万级也不触发。按 4 字节≈1 token 估算更贴近真实
    密度（中文 3 字节≈0.75 token/字、英文 4 字符≈1 token），让熔断与压缩真正生效。
    """
    return (len(text.encode("utf-8")) + 3) // 4 + 1


def _truncate_to_budget(text: str, budget: int) -> str:
    """按 token 预算截断摘要（机械兜底）：返回估算 ≤ budget 的最长前缀。

    二分查找（_estimate_tokens 单调递增）：O(log n) 次估算，摘要短开销可忽略。
    截断点可能落在句中间——语义不完整由调用方附加 SUMMARY_TRUNCATE_MARK 显式标注。
    """
    if _estimate_tokens(text) <= budget:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi) // 2
        if _estimate_tokens(text[:mid]) <= budget:
            lo = mid + 1
        else:
            hi = mid
    return text[:max(0, lo - 1)]


def _parse_message_options(raw) -> list:
    """解析 messages.options 列（JSON 数组字符串）为 list；空/损坏返回 []。"""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(o) for o in parsed if o and str(o).strip()]
    except (ValueError, TypeError):
        pass
    return []


def _parse_message_images(raw) -> list:
    """解析 messages.images 列（JSON 数组字符串，base64 data URL 或本地路径）为 list；空/损坏返回 []。"""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(i) for i in parsed if i and str(i).strip()]
    except (ValueError, TypeError):
        pass
    return []


def _parse_message_videos(raw) -> list:
    return _parse_message_images(raw)


def _parse_message_attachments(raw) -> list:
    """解析 messages.attachments 列（JSON 数组，元素为 {name, path}；兼容存量字符串元素）为对象数组。"""
    if not raw:
        return []
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    out: list = []
    for a in parsed:
        if isinstance(a, str):
            s = a.strip()
            if not s:
                continue
            try:
                a = ast.literal_eval(s)
            except (ValueError, SyntaxError):
                out.append({"name": os.path.basename(s), "path": s})
                continue
        if not isinstance(a, dict):
            continue
        path = str(a.get("path") or "").strip()
        if not path:
            continue
        out.append({"name": str(a.get("name") or "").strip() or os.path.basename(path), "path": path})
    return out


def _parse_expertise(raw) -> list:
    """解析 conversations.expertise 列（JSON 数组字符串）为 list；空/损坏返回 []。"""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(e) for e in parsed if e and str(e).strip()]
    except (ValueError, TypeError):
        pass
    return []


def _parse_tokens_total(raw) -> int:
    """解析 pipeline_state.tokens_by_role 列（JSON 对象）为各角色 token 合计；空/损坏返回 0。"""
    if not raw:
        return 0
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return int(sum(v for v in parsed.values() if isinstance(v, (int, float))))
    except (ValueError, TypeError):
        pass
    return 0


def _created_at_to_ms(value) -> int | None:
    dt = _parse_iso_dt(value)
    if dt is None:
        return None
    try:
        return int(dt.timestamp() * 1000)
    except (ValueError, OverflowError, OSError):
        return None


def _locked(fn):
    """R1：MemoryManager 方法锁装饰器（sqlite3 单连接跨线程互斥）。

    check_same_thread=False 仅关闭 Python 层线程归属检查，不等于线程安全；
    多线程并发 execute/commit 会抛 Recursive use of cursors 或产生写竞态。
    用 RLock 保护（同一线程嵌套调用可重入：clear_projects→delete_project 等）。
    async 压缩方法不用本装饰器（锁需覆盖整个协程体，见方法内手动 with）。
    """
    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        with self.conn_lock:
            return fn(self, *args, **kwargs)
    return wrapper


class MemoryManager:
    def __init__(self, data_dir: str | None = None):
        if data_dir is None:
            data_dir = get_data_dir()
        self.data_dir = data_dir
        self.db_file = os.path.join(self.data_dir, "chat.db")
        self.memory_dir = os.path.join(self.data_dir, "memory")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.memory_dir, exist_ok=True)
        self.conn = sqlite3.connect(self.db_file, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        
        
        
        self.conn_lock = threading.RLock()
        self.conn.execute("PRAGMA busy_timeout = 5000")
        
        try:
            self.conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.Error:
            pass  
        
        
        
        try:
            self.conn.execute("PRAGMA synchronous = NORMAL")
        except sqlite3.Error:
            pass
        
        self.conn.execute("PRAGMA foreign_keys = ON")
        
        self._compress_locks: dict[str, asyncio.Lock] = {}
        self._scene_switch_locks: dict[str, asyncio.Lock] = {}
        self._init_db()
        self._cleanup_orphans()
        
        self.summarizer = None
        self.fact_extractor = None
        self._last_fact_candidates: list[dict] = []
        
        
        
        self.on_conversation_deleted = None

    def _init_db(self):
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                workspace TEXT NOT NULL DEFAULT '',
                scene TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                deleted_at TEXT DEFAULT NULL
            );
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                title TEXT DEFAULT '',
                scenario TEXT DEFAULT 'general',
                parent_id TEXT DEFAULT NULL,
                project_id TEXT DEFAULT NULL,
                model TEXT DEFAULT '',
                expertise TEXT DEFAULT '',
                last_compress_id INTEGER DEFAULT 0,
                compress_consecutive INTEGER DEFAULT 0,
                last_fold_msg_id INTEGER DEFAULT 0,
                auto_scene_switched INTEGER DEFAULT 0,
                compress_watermark INTEGER DEFAULT 0,
                pyramid_level0_count INTEGER DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (project_id) REFERENCES projects(id)
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                msg_type TEXT DEFAULT 'normal',
                source TEXT DEFAULT 'direct',
                created_at TEXT NOT NULL,
                FOREIGN KEY (conversation_id) REFERENCES conversations(id)
            );
            CREATE TABLE IF NOT EXISTS doc_cache (
                conv_id TEXT NOT NULL,
                path TEXT NOT NULL,
                mtime REAL NOT NULL DEFAULT 0,
                size INTEGER NOT NULL DEFAULT 0,
                hash TEXT NOT NULL DEFAULT '',
                last_mention_id INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (conv_id, path)
            );
            CREATE TABLE IF NOT EXISTS memory_items (
                id TEXT PRIMARY KEY,
                project_id TEXT,
                conversation_id TEXT,
                kind TEXT NOT NULL,
                subject TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                scope TEXT NOT NULL,
                source_type TEXT NOT NULL,
                source_id TEXT NOT NULL DEFAULT '',
                confidence REAL NOT NULL DEFAULT 0.5,
                importance REAL NOT NULL DEFAULT 0.5,
                status TEXT NOT NULL DEFAULT 'active',
                valid_from INTEGER NOT NULL,
                valid_until INTEGER,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                last_accessed_at INTEGER,
                access_count INTEGER NOT NULL DEFAULT 0,
                metadata TEXT NOT NULL DEFAULT '{}'
            );
        """)
        # 记忆设计阶段 B 第一步：消息 FTS5 全文索引（只建库，检索在后续阶段接入）。
        # FTS5 不可用（如旧版 SQLite 编译缺 FTS5）时降级为 self._fts_ok=False，其余行为不变。
        self._fts_ok = False
        try:
            self.conn.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS message_fts USING fts5(content)"
            )
        except sqlite3.OperationalError:
            self._fts_ok = False
        else:
            self._fts_ok = True
            # 消息 FTS 触发器：新增/删除消息时同步索引（此前被误删，此处恢复）。
            # 幂等重建：先 DROP 旧触发器再 CREATE，确保已有库的错误旧触发器被替换为新定义。
            # message_fts 是内部内容表 fts5(content)，'delete' 命令仅外部内容表可用，删除直接删行。
            self.conn.execute("DROP TRIGGER IF EXISTS message_fts_ai")
            self.conn.execute("DROP TRIGGER IF EXISTS message_fts_ad")
            self.conn.execute(
                "CREATE TRIGGER IF NOT EXISTS message_fts_ai AFTER INSERT ON messages "
                "WHEN new.msg_type != 'draft' "
                "BEGIN INSERT INTO message_fts(rowid, content) VALUES (new.id, new.content); END"
            )
            self.conn.execute(
                "CREATE TRIGGER IF NOT EXISTS message_fts_ad AFTER DELETE ON messages "
                "BEGIN DELETE FROM message_fts WHERE rowid = old.id; END"
            )
            # 存量消息回填 FTS 索引（幂等，仅补缺失行）。
            self._backfill_message_fts()
        self._migrate()
        self.conn.commit()

    def _backfill_message_fts(self):
        """存量消息回填 FTS 索引（幂等）；失败仅记录告警，不影响主流程。"""
        try:
            self.conn.execute(
                "INSERT INTO message_fts(rowid, content) "
                "SELECT id, content FROM messages "
                "WHERE content IS NOT NULL AND content != '' "
                "AND NOT EXISTS (SELECT 1 FROM message_fts WHERE rowid = messages.id)"
            )
            self.conn.commit()
        except Exception as e:  # noqa: BLE001 - 吞掉所有异常，仅记录告警
            try:
                self.conn.rollback()
            except Exception:
                pass
            logger.warning("message_fts 存量回填失败: %s", e)

    def _cleanup_orphans(self):
        """启动时兜底清理孤儿数据（chat-fix-plan C2 §4）。

        删除会话与在途写入存在竞态（单连接供 WS/REST 协程共享），外键虽已开启，
        仍可能残留孤儿 messages；pipeline_state 无外键，更需显式清理。
        v3.18（§12#56）：顺带物理删除存量 raw 备份目录（raw 退役，归档标记承接审计）。
        """
        try:
            self.conn.execute(
                "DELETE FROM messages WHERE conversation_id NOT IN (SELECT id FROM conversations)"
            )
            for r in self.conn.execute(
                "SELECT id, content, COALESCE(reasoning_content, '') FROM messages WHERE msg_type = 'draft'"
            ).fetchall():
                self.conn.execute(
                    "UPDATE messages SET msg_type = 'interrupted' WHERE id = ?", (r[0],)
                )
                try:
                    self.conn.execute("DELETE FROM message_fts WHERE rowid = ?", (r[0],))
                    if (r[1] or "").strip():
                        self.conn.execute(
                            "INSERT INTO message_fts(rowid, content) VALUES (?, ?)", (r[0], r[1])
                        )
                except sqlite3.Error:
                    pass
            
            tbl = self.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='pipeline_state'"
            ).fetchone()
            if tbl:
                self.conn.execute(
                    "DELETE FROM pipeline_state WHERE conv_id NOT IN (SELECT id FROM conversations)"
                )
            self.conn.commit()
        except Exception:
            self.conn.rollback()
        
        try:
            if os.path.isdir(self.memory_dir):
                import shutil

                for entry in os.listdir(self.memory_dir):
                    raw_dir = os.path.join(self.memory_dir, entry, "raw")
                    if os.path.isdir(raw_dir):
                        shutil.rmtree(raw_dir, ignore_errors=True)
        except Exception:
            pass

    def _migrate(self):
        
        proj_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(projects)").fetchall()}
        if "scene" not in proj_cols:
            self.conn.execute("ALTER TABLE projects ADD COLUMN scene TEXT DEFAULT ''")
        if "deleted_at" not in proj_cols:
            self.conn.execute("ALTER TABLE projects ADD COLUMN deleted_at TEXT DEFAULT NULL")
        existing_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(conversations)").fetchall()}
        if "parent_id" not in existing_cols:
            self.conn.execute("ALTER TABLE conversations ADD COLUMN parent_id TEXT DEFAULT NULL")
        if "project_id" not in existing_cols:
            self.conn.execute("ALTER TABLE conversations ADD COLUMN project_id TEXT DEFAULT NULL")
        if "model" not in existing_cols:
            self.conn.execute("ALTER TABLE conversations ADD COLUMN model TEXT DEFAULT ''")
        if "expertise" not in existing_cols:
            self.conn.execute("ALTER TABLE conversations ADD COLUMN expertise TEXT DEFAULT ''")
        if "profile_last_msg_id" in existing_cols:
            
            
            try:
                self.conn.execute("ALTER TABLE conversations DROP COLUMN profile_last_msg_id")
            except sqlite3.OperationalError:
                pass
        if "role_overrides" not in existing_cols:
            self.conn.execute("ALTER TABLE conversations ADD COLUMN role_overrides TEXT DEFAULT ''")
        if "permission_mode" not in existing_cols:
            self.conn.execute("ALTER TABLE conversations ADD COLUMN permission_mode TEXT DEFAULT ''")
        if "skill" not in existing_cols:
            self.conn.execute("ALTER TABLE conversations ADD COLUMN skill TEXT DEFAULT ''")
        if "last_compress_id" not in existing_cols:
            self.conn.execute("ALTER TABLE conversations ADD COLUMN last_compress_id INTEGER DEFAULT 0")
        if "compress_consecutive" not in existing_cols:
            
            
            self.conn.execute("ALTER TABLE conversations ADD COLUMN compress_consecutive INTEGER DEFAULT 0")
        if "last_fold_msg_id" not in existing_cols:
            
            
            self.conn.execute("ALTER TABLE conversations ADD COLUMN last_fold_msg_id INTEGER DEFAULT 0")
        if "auto_scene_switched" not in existing_cols:
            
            
            self.conn.execute("ALTER TABLE conversations ADD COLUMN auto_scene_switched INTEGER DEFAULT 0")
        
        
        
        if "compress_watermark" not in existing_cols:
            self.conn.execute("ALTER TABLE conversations ADD COLUMN compress_watermark INTEGER DEFAULT 0")
        
        if "pyramid_level0_count" not in existing_cols:
            self.conn.execute("ALTER TABLE conversations ADD COLUMN pyramid_level0_count INTEGER DEFAULT 0")
        if "reading_notes" not in existing_cols:
            
            
            self.conn.execute("ALTER TABLE conversations ADD COLUMN reading_notes TEXT DEFAULT ''")

        if "sort_at" not in existing_cols:
            self.conn.execute("ALTER TABLE conversations ADD COLUMN sort_at TEXT DEFAULT NULL")
        if "starred" not in existing_cols:
            self.conn.execute("ALTER TABLE conversations ADD COLUMN starred INTEGER DEFAULT 0")

        msg_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(messages)").fetchall()}
        if "source" not in msg_cols:
            self.conn.execute("ALTER TABLE messages ADD COLUMN source TEXT DEFAULT 'direct'")
        if "speaker" not in msg_cols:
            self.conn.execute("ALTER TABLE messages ADD COLUMN speaker TEXT DEFAULT ''")
        if "options" not in msg_cols:
            
            
            
            
            
            self.conn.execute("ALTER TABLE messages ADD COLUMN options TEXT DEFAULT ''")
        if "images" not in msg_cols:
            
            
            
            self.conn.execute("ALTER TABLE messages ADD COLUMN images TEXT DEFAULT ''")
        if "videos" not in msg_cols:
            self.conn.execute("ALTER TABLE messages ADD COLUMN videos TEXT DEFAULT ''")
        if "image_desc" not in msg_cols:
            
            
            
            self.conn.execute("ALTER TABLE messages ADD COLUMN image_desc TEXT DEFAULT ''")
        if "reasoning_content" not in msg_cols:
            
            
            
            self.conn.execute("ALTER TABLE messages ADD COLUMN reasoning_content TEXT DEFAULT ''")
        if "turn_duration_ms" not in msg_cols:
            
            
            
            self.conn.execute("ALTER TABLE messages ADD COLUMN turn_duration_ms INTEGER")
        if "attachments" not in msg_cols:
            
            
            
            self.conn.execute("ALTER TABLE messages ADD COLUMN attachments TEXT DEFAULT ''")
        if "client_msg_id" not in msg_cols:
            self.conn.execute("ALTER TABLE messages ADD COLUMN client_msg_id TEXT DEFAULT ''")
        if "addressee" not in msg_cols:
            self.conn.execute("ALTER TABLE messages ADD COLUMN addressee TEXT DEFAULT ''")

        
        
        
        try:
            prof_rows = self.conn.execute("SELECT * FROM user_profile").fetchall()
            if prof_rows:
                backup_path = os.path.join(self.data_dir, "legacy_profile_backup.json")
                with open(backup_path, "w", encoding="utf-8") as f:
                    json.dump([list(r) for r in prof_rows], f, ensure_ascii=False, indent=1)
        except Exception:
            pass
        self.conn.execute("DROP TABLE IF EXISTS user_profile")

        
        doc_tbl = self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='doc_cache'"
        ).fetchone()
        if not doc_tbl:
            self.conn.execute(
                "CREATE TABLE doc_cache ("
                "conv_id TEXT NOT NULL,"
                "path TEXT NOT NULL,"
                "mtime REAL NOT NULL DEFAULT 0,"
                "size INTEGER NOT NULL DEFAULT 0,"
                "hash TEXT NOT NULL DEFAULT '',"
                "last_mention_id INTEGER NOT NULL DEFAULT 0,"
                "updated_at TEXT NOT NULL,"
                "PRIMARY KEY (conv_id, path)"
                ")"
            )
        else:
            doc_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(doc_cache)").fetchall()}
            if "last_mention_id" not in doc_cols:
                self.conn.execute("ALTER TABLE doc_cache ADD COLUMN last_mention_id INTEGER NOT NULL DEFAULT 0")

    

    def _ensure_project_memory_file(self, workspace: str) -> bool:
        """项目记忆文件初始化：workspace 存在且记忆文件缺失时创建 0 字节空文件。

        workspace 不存在 → 跳过（不越权创建目录树）；config.project_memory_path 显式
        配置优先（与 /api/project-memory 路径解析一致）；失败仅告警，不阻断建项目。
        """
        try:
            if not workspace or not os.path.isdir(workspace):
                return False
            from backend.config import load_config
            from backend.memory.files import ensure_memory_file, resolve_project_memory_path

            cfg = load_config()
            path = str(cfg.get("project_memory_path") or "").strip() or resolve_project_memory_path(cfg, workspace)
            if not path or not ensure_memory_file(path):
                return False
            logger.info("项目记忆文件已就绪: %s", path)
            return True
        except Exception as e:
            logger.warning("项目记忆文件初始化失败（不影响项目创建）: %s", e)
            return False

    @_locked
    def find_project_by_workspace(self, workspace: str) -> dict | None:
        """按工作目录归一化查重：同目录（含大小写/junction/.. 差异）视为同一项目。"""
        target = _norm_ws(workspace)
        for p in self.list_projects():
            if _norm_ws(p.get("workspace") or "") == target:
                return p
        return None

    @_locked
    def create_project(self, name: str, workspace: str, scene: str = "") -> dict:
        existing = self.find_project_by_workspace(workspace)
        if existing is not None:
            self._ensure_project_memory_file(existing.get("workspace") or workspace)
            return {**existing, "already_exists": True}
        absolute = os.path.abspath(workspace)
        target = _norm_ws(workspace)
        revived = None
        for p in self.list_deleted_projects():
            if _norm_ws(p.get("workspace") or "") == target:
                revived = p
                break
        now = datetime.now(timezone.utc).isoformat()
        if revived is not None:
            new_scene = scene or (revived.get("scene") or "")
            self.conn.execute(
                "UPDATE projects SET name = ?, workspace = ?, scene = ?, deleted_at = NULL, updated_at = ? WHERE id = ?",
                (name, absolute, new_scene, now, revived["id"]),
            )
            self.conn.commit()
            self._ensure_project_memory_file(absolute)
            return {
                "id": revived["id"],
                "name": name,
                "workspace": absolute,
                "scene": new_scene,
                "created_at": revived.get("created_at") or now,
                "updated_at": now,
                "revived": True,
            }
        proj_id = str(uuid.uuid4())
        self.conn.execute(
            "INSERT INTO projects (id, name, workspace, scene, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (proj_id, name, absolute, scene, now, now),
        )
        self.conn.commit()
        self._ensure_project_memory_file(absolute)
        return {"id": proj_id, "name": name, "workspace": absolute, "scene": scene, "created_at": now, "updated_at": now}

    @_locked
    def list_projects(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT id, name, workspace, scene, created_at, updated_at FROM projects "
            "WHERE deleted_at IS NULL ORDER BY created_at ASC"
        ).fetchall()
        return [
            {"id": r[0], "name": r[1], "workspace": r[2], "scene": r[3] or "", "created_at": r[4], "updated_at": r[5]}
            for r in rows
        ]

    @_locked
    def list_deleted_projects(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT id, name, workspace, scene, created_at, updated_at, deleted_at FROM projects "
            "WHERE deleted_at IS NOT NULL ORDER BY deleted_at DESC"
        ).fetchall()
        return [
            {"id": r[0], "name": r[1], "workspace": r[2], "scene": r[3] or "", "created_at": r[4],
             "updated_at": r[5], "deleted_at": r[6]}
            for r in rows
        ]

    @_locked
    def get_project(self, proj_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT id, name, workspace, scene, created_at, updated_at FROM projects "
            "WHERE id = ? AND deleted_at IS NULL",
            (proj_id,),
        ).fetchone()
        if not row:
            return None
        return {"id": row[0], "name": row[1], "workspace": row[2], "scene": row[3] or "", "created_at": row[4], "updated_at": row[5]}

    @_locked
    def count_project_facts(self, project_id: str) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) FROM memory_items WHERE project_id = ? AND status IN ('active', 'pending')",
            (project_id,),
        ).fetchone()
        return int(row[0] or 0) if row else 0

    @_locked
    def update_project(self, proj_id: str, name: str):
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "UPDATE projects SET name = ?, updated_at = ? WHERE id = ?",
            (name, now, proj_id),
        )
        self.conn.commit()

    @_locked
    def update_project_scene(self, proj_id: str, scene: str):
        """更新项目应用场景（空串 = 清除）。新会话创建时继承该场景。"""
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "UPDATE projects SET scene = ?, updated_at = ? WHERE id = ?",
            (scene, now, proj_id),
        )
        self.conn.commit()

    @_locked
    def update_project_workspace(self, proj_id: str, path: str):
        """更新项目工作目录（R1：替代 main.py 裸 memory.conn 访问，统一走方法+锁）。

        目标目录被其他项目占用时抛 ValueError（防同一目录多项目 → 记忆/会话分裂）。
        """
        target = os.path.abspath(path)
        for p in self.list_projects():
            if p["id"] == proj_id:
                continue
            if _norm_ws(p.get("workspace") or "") == _norm_ws(target):
                raise ValueError(f"该工作目录已被项目「{p.get('name') or p['id']}」使用")
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "UPDATE projects SET workspace = ?, updated_at = ? WHERE id = ?",
            (target, now, proj_id),
        )
        self.conn.commit()

    @_locked
    def delete_project(self, proj_id: str):
        conv_ids = [
            r[0]
            for r in self.conn.execute(
                "SELECT id FROM conversations WHERE project_id = ?", (proj_id,)
            ).fetchall()
        ]
        for cid in conv_ids:
            if self.get_conversation(cid) is None:
                continue
            self.delete_conversation(cid)
        now = datetime.now(timezone.utc).isoformat()
        self.conn.execute(
            "UPDATE projects SET deleted_at = ?, updated_at = ? WHERE id = ?",
            (now, now, proj_id),
        )
        self.conn.commit()

    @_locked
    def clear_projects(self):
        """清空所有项目及其会话、消息、pipeline_state、记忆目录，
        以及无项目归属的孤儿会话（project_id IS NULL，如未选项目时创建的历史会话）。"""
        for proj in self.list_projects():
            self.delete_project(proj["id"])
        
        
        orphan_ids = [
            r[0]
            for r in self.conn.execute(
                "SELECT id FROM conversations WHERE project_id IS NULL"
            ).fetchall()
        ]
        for cid in orphan_ids:
            self.delete_conversation(cid)
        
        try:
            self.conn.execute(
                "DELETE FROM pipeline_state WHERE conv_id NOT IN (SELECT id FROM conversations)"
            )
            self.conn.commit()
        except Exception:
            pass

    @_locked
    def get_project_by_conversation(self, conv_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT p.id, p.name, p.workspace FROM projects p "
            "JOIN conversations c ON c.project_id = p.id WHERE c.id = ?",
            (conv_id,),
        ).fetchone()
        if not row:
            return None
        return {"id": row[0], "name": row[1], "workspace": row[2]}

    

    @_locked
    def create_conversation(self, parent_id: str | None = None, model: str = "", project_id: str | None = None) -> dict:
        conv_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        title = "新会话" if not parent_id else "子任务"
        try:
            self.conn.execute(
                "INSERT INTO conversations (id, title, scenario, parent_id, project_id, model, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (conv_id, title, "general", parent_id, project_id, model, now, now),
            )
        except sqlite3.IntegrityError:
            
            
            self.conn.rollback()
            self.conn.execute(
                "INSERT INTO conversations (id, title, scenario, parent_id, project_id, model, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (conv_id, title, "general", parent_id, None, model, now, now),
            )
        self.conn.commit()
        return {"id": conv_id, "title": title, "scenario": "general", "parent_id": parent_id, "project_id": project_id, "model": model, "created_at": now, "updated_at": now}

    @_locked
    def set_scenario(self, conv_id: str, scenario: str):
        self.conn.execute("UPDATE conversations SET scenario = ? WHERE id = ?", (scenario, conv_id))
        self.conn.commit()

    @_locked
    def get_scenario(self, conv_id: str) -> str:
        row = self.conn.execute("SELECT scenario FROM conversations WHERE id = ?", (conv_id,)).fetchone()
        return row[0] if row else "general"

    @_locked
    def list_conversations(self, project_id: str | None = None) -> list[dict]:
        if project_id:
            rows = self.conn.execute(
                "SELECT id, title, scenario, parent_id, project_id, model, expertise, skill, permission_mode, created_at, updated_at, starred FROM conversations WHERE project_id = ? ORDER BY COALESCE(NULLIF(sort_at, ''), updated_at) DESC",
                (project_id,),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT id, title, scenario, parent_id, project_id, model, expertise, skill, permission_mode, created_at, updated_at, starred FROM conversations ORDER BY COALESCE(NULLIF(sort_at, ''), updated_at) DESC"
            ).fetchall()
        return [
            {"id": r[0], "title": r[1], "scenario": r[2], "parent_id": r[3], "project_id": r[4], "model": r[5], "expertise": _parse_expertise(r[6]), "skill": r[7] or "", "permission_mode": (r[8] or "").strip(), "created_at": r[9], "updated_at": r[10], "starred": bool(r[11])}
            for r in rows
        ]

    @_locked
    def list_conversations_with_stats(self, project_id: str | None = None) -> list[dict]:
        """会话列表 + 编排态摘要（mode/cost_total/tokens_total）：一条 LEFT JOIN 查询。

        逐会话 exists+load 会反序列化整行 PipelineState（idempotency_map 等大列单行可达数十 KB），
        这里是列表接口的主要开销来源；摘要只取三个小列。pipeline_state 缺失（旧库）时回退。
        """
        sql = (
            "SELECT c.id, c.title, c.scenario, c.parent_id, c.project_id, c.model, c.expertise, "
            "c.skill, c.permission_mode, c.created_at, c.updated_at, "
            "p.mode, p.cost_total, p.tokens_by_role, c.sort_at, c.starred "
            "FROM conversations c LEFT JOIN pipeline_state p ON p.conv_id = c.id"
        )
        params: tuple = ()
        if project_id:
            sql += " WHERE c.project_id = ?"
            params = (project_id,)
        sql += " ORDER BY COALESCE(NULLIF(c.sort_at, ''), c.updated_at) DESC"
        try:
            rows = self.conn.execute(sql, params).fetchall()
        except Exception:
            return [
                {**c, "mode": "", "cost_total": 0.0, "tokens_total": 0}
                for c in self.list_conversations(project_id)
            ]
        return [
            {
                "id": r[0], "title": r[1], "scenario": r[2], "parent_id": r[3], "project_id": r[4],
                "model": r[5], "expertise": _parse_expertise(r[6]), "skill": r[7] or "",
                "permission_mode": (r[8] or "").strip(), "created_at": r[9], "updated_at": r[10],
                "mode": r[11] or "", "cost_total": float(r[12] or 0.0),
                "tokens_total": _parse_tokens_total(r[13]),
                "sort_at": r[14] or "",
                "starred": bool(r[15]),
            }
            for r in rows
        ]

    @_locked
    def set_conversation_sort(self, conv_id: str, sort_at: str | None = None) -> bool:
        """写入会话排序键（侧栏「移到顶部」）：只改 sort_at，不动 updated_at。"""
        if self.get_conversation(conv_id) is None:
            return False
        value = sort_at or datetime.now(timezone.utc).isoformat()
        self.conn.execute("UPDATE conversations SET sort_at = ? WHERE id = ?", (value, conv_id))
        self.conn.commit()
        return True

    @_locked
    def set_conversation_starred(self, conv_id: str, starred: bool) -> bool:
        if self.get_conversation(conv_id) is None:
            return False
        self.conn.execute("UPDATE conversations SET starred = ? WHERE id = ?", (1 if starred else 0, conv_id))
        self.conn.commit()
        return True

    @_locked
    def get_conversation(self, conv_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT id, title, scenario, parent_id, project_id, model, expertise, skill, permission_mode, created_at, updated_at FROM conversations WHERE id = ?",
            (conv_id,),
        ).fetchone()
        if not row:
            return None
        return {"id": row[0], "title": row[1], "scenario": row[2], "parent_id": row[3], "project_id": row[4], "model": row[5], "expertise": _parse_expertise(row[6]), "skill": row[7] or "", "permission_mode": (row[8] or "").strip(), "created_at": row[9], "updated_at": row[10]}

    @_locked
    def ensure_conversation(self, conv_id: str, project_id: str | None = None) -> bool:
        """确保会话记录存在（WS 直连 / 恢复场景：前端可能未先 POST /api/conversations）。

        不存在则按指定 id 创建并返回 True；已存在返回 False。失败（外键等）返回 False。
        """
        if self.get_conversation(conv_id):
            return False
        now = datetime.now(timezone.utc).isoformat()
        try:
            self.conn.execute(
                "INSERT INTO conversations (id, title, scenario, parent_id, project_id, model, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (conv_id, "新会话", "general", None, project_id, "", now, now),
            )
            self.conn.commit()
            return True
        except Exception:
            self.conn.rollback()
            return False

    @_locked
    def get_child_conversations(self, parent_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT id, title, scenario, parent_id, project_id, model, expertise, skill, created_at, updated_at FROM conversations WHERE parent_id = ? ORDER BY created_at ASC",
            (parent_id,),
        ).fetchall()
        return [
            {"id": r[0], "title": r[1], "scenario": r[2], "parent_id": r[3], "project_id": r[4], "model": r[5], "expertise": _parse_expertise(r[6]), "skill": r[7], "created_at": r[8], "updated_at": r[9]}
            for r in rows
        ]

    @_locked
    def set_model(self, conv_id: str, model: str):
        self.conn.execute("UPDATE conversations SET model = ? WHERE id = ?", (model, conv_id))
        self.conn.commit()

    @_locked
    def get_messages(self, conv_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT id, role, content, msg_type, source, speaker, options, images, videos, image_desc, COALESCE(reasoning_content, ''), turn_duration_ms, client_msg_id, created_at, attachments FROM messages WHERE conversation_id = ? ORDER BY id",
            (conv_id,),
        ).fetchall()
        return [
            {"id": r[0], "role": r[1], "content": r[2], "msg_type": r[3], "source": r[4] or "direct",
             "speaker": r[5] or "", "options": _parse_message_options(r[6]),
             "images": _parse_message_images(r[7]), "videos": _parse_message_videos(r[8]), "image_desc": r[9] or "",
             
             
             "reasoning_content": r[10] or "",
             
             "turn_duration_ms": r[11], "client_msg_id": r[12] or "",
             "ts": _created_at_to_ms(r[13]),
             "attachments": _parse_message_attachments(r[14])}
            for r in rows
        ]

    @_locked
    def get_messages_page(
        self,
        conv_id: str,
        before_id: int | None = None,
        around_id: int | None = None,
        limit: int = 10,
    ) -> tuple[list[dict], bool]:
        """消息分页查询（前端消息区按需加载历史）。

        - 缺省：返回最近 limit 条（id 升序）——首屏只取尾部一页；
        - before_id：返回 id < before_id 的最近 limit 条——向上滚动取「更早一页」；
        - around_id：返回以该消息为中心的最多 limit 条（前半 + 自身 + 后半）——
          定位跳转（锚定未加载消息）时取目标附近一页。
        返回 (messages, has_more)：has_more 表示是否还存在比本页最早一条更早的消息，
        前端据此决定是否继续向上分页。行字段与 get_messages 完全一致。
        """
        try:
            limit = max(1, min(int(limit or 10), 100))
        except (TypeError, ValueError):
            limit = 10
        cols = (
            "id, role, content, msg_type, source, speaker, options, images, videos, image_desc, "
            "COALESCE(reasoning_content, ''), turn_duration_ms, client_msg_id, created_at, attachments"
        )
        base = f"SELECT {cols} FROM messages WHERE conversation_id = ?"

        def _row(r) -> dict:
            return {
                "id": r[0], "role": r[1], "content": r[2], "msg_type": r[3],
                "source": r[4] or "direct", "speaker": r[5] or "",
                "options": _parse_message_options(r[6]),
                "images": _parse_message_images(r[7]), "videos": _parse_message_videos(r[8]),
                "image_desc": r[9] or "",
                "reasoning_content": r[10] or "", "turn_duration_ms": r[11],
                "client_msg_id": r[12] or "", "ts": _created_at_to_ms(r[13]),
                "attachments": _parse_message_attachments(r[14]),
            }

        if around_id:
            half = limit // 2
            before_rows = self.conn.execute(
                base + " AND id < ? ORDER BY id DESC LIMIT ?", (conv_id, around_id, half)
            ).fetchall()
            at_row = self.conn.execute(
                base + " AND id = ?", (conv_id, around_id)
            ).fetchone()
            remaining = limit - len(before_rows) - (1 if at_row else 0)
            after_rows: list = []
            if remaining > 0:
                after_rows = self.conn.execute(
                    base + " AND id > ? ORDER BY id ASC LIMIT ?", (conv_id, around_id, remaining)
                ).fetchall()
            rows = list(reversed(before_rows)) + ([at_row] if at_row else []) + list(after_rows)
        elif before_id:
            rows = list(reversed(self.conn.execute(
                base + " AND id < ? ORDER BY id DESC LIMIT ?", (conv_id, before_id, limit)
            ).fetchall()))
        else:
            rows = list(reversed(self.conn.execute(
                base + " ORDER BY id DESC LIMIT ?", (conv_id, limit)
            ).fetchall()))
        has_more = False
        if rows:
            older = self.conn.execute(
                "SELECT 1 FROM messages WHERE conversation_id = ? AND id < ? LIMIT 1",
                (conv_id, rows[0][0]),
            ).fetchone()
            has_more = older is not None
        return [_row(r) for r in rows], has_more

    @_locked
    def get_messages_incremental(self, conv_id: str, after_id: int, limit: int = 500) -> tuple[list[dict], bool]:
        """增量拉取 after_id 之后的消息（全字段，重连补拉/断线增量），id 升序。

        与 get_messages_since（提及检测用的精简行）不同，本方法返回与 get_messages
        完全一致的全字段行；limit 上限 500，超出部分由前端以新的 after_id 续拉。
        has_more 语义与 get_messages_page 一致：是否还存在更早消息。
        """
        try:
            limit = max(1, min(int(limit or 500), 500))
        except (TypeError, ValueError):
            limit = 500
        cols = (
            "id, role, content, msg_type, source, speaker, options, images, videos, image_desc, "
            "COALESCE(reasoning_content, ''), turn_duration_ms, client_msg_id, created_at, attachments"
        )
        rows = self.conn.execute(
            f"SELECT {cols} FROM messages WHERE conversation_id = ? AND id > ? "
            "AND (msg_type IS NULL OR msg_type != 'draft') ORDER BY id ASC LIMIT ?",
            (conv_id, after_id, limit),
        ).fetchall()
        if not rows:
            older = self.conn.execute(
                "SELECT 1 FROM messages WHERE conversation_id = ? AND id <= ? LIMIT 1",
                (conv_id, after_id),
            ).fetchone()
            return [], older is not None
        older = self.conn.execute(
            "SELECT 1 FROM messages WHERE conversation_id = ? AND id < ? LIMIT 1",
            (conv_id, rows[0][0]),
        ).fetchone()
        return [
            {"id": r[0], "role": r[1], "content": r[2], "msg_type": r[3],
             "source": r[4] or "direct", "speaker": r[5] or "",
             "options": _parse_message_options(r[6]),
             "images": _parse_message_images(r[7]), "videos": _parse_message_videos(r[8]),
             "image_desc": r[9] or "",
             "reasoning_content": r[10] or "", "turn_duration_ms": r[11], "client_msg_id": r[12] or "",
             "ts": _created_at_to_ms(r[13]), "attachments": _parse_message_attachments(r[14])}
            for r in rows
        ], older is not None

    @_locked
    def get_user_message_index(self, conv_id: str, limit: int = 200) -> list[dict]:
        """用户消息锚点索引（迷你地图定位入口）：最近 limit 条 user 消息的 (id, 摘要)。

        前端迷你地图据此展示全部轮次锚点（含未加载进窗口的更早轮次），
        点击未加载锚点时经 around_id 分页取目标附近一页后定位。

        口径与 get_messages_page（聊天区分页数据源）一致：只按 role='user' 过滤，
        不排除 msg_type='archived'——记忆归档机制会把窗口外 user 消息标记为
        archived，聊天区翻页可见这些轮次，索引若排除会导致对话页签条目数
        远少于聊天区实际轮次数（缺陷：五六十轮的会话页签只显示个位数）。
        """
        try:
            limit = max(1, min(int(limit or 200), 500))
        except (TypeError, ValueError):
            limit = 200
        rows = self.conn.execute(
            "SELECT id, REPLACE(SUBSTR(content, 1, 60), CHAR(10), ' ') FROM messages "
            "WHERE conversation_id = ? AND role = 'user' "
            "ORDER BY id DESC LIMIT ?",
            (conv_id, limit),
        ).fetchall()
        return [{"id": r[0], "snippet": (r[1] or "").strip()} for r in reversed(rows)]

    @_locked
    def get_recent_messages(self, conv_id: str, tail: int = 40) -> list[dict]:
        """历史注入窗口查询。

        summary_pyramid=on（记忆与上下文管理机制设计 v1.0 定稿 §3.1/§3.4）：
        - 保留窗口 = 最近 keep_recent_turns 轮的 user/assistant 原文（user 超
          user_input_limit 截断 + 指针）；窗口内 tool 行 → 占位指针注入
          （`[tool: 工具名 结果约N字符] + chatId`），窗口外原文只可检索不注入；
        - 摘要金字塔 = 每层最新 1 段（level 分组，剥离 JSON 元数据），对数级段数；
        - 存量无元数据 summary / delegate / pipeline 行 → 锚点全量注入。
        summary_pyramid=off：旧逻辑（PERF-7）——摘要/交接/委派回填全量 + 最近
        tail 条 user/assistant，行为不变（无损回退）。

        v3.87：返回项补 created_at（UTC ISO 原值）。2026-11-13 起注入层不再前置
        时间标签，created_at 供 search_history 等检索结果标注本地时间。
        """
        if _pyramid_cfg(config_var.get())[0]:
            return self._recent_messages_pyramid(conv_id)
        rows = self.conn.execute(
            "SELECT id, role, content, msg_type, source, speaker, options, images, image_desc, COALESCE(reasoning_content, ''), COALESCE(addressee, ''), COALESCE(created_at, '') FROM messages "
            "WHERE conversation_id = ? "
            "AND (msg_type IN ('summary','pipeline','delegate') "
            "     OR (role IN ('user','assistant') "
            "         AND (msg_type IS NULL OR msg_type NOT IN ('internal','summary','pipeline','delegate','archived','index')))) "
            "ORDER BY id",
            (conv_id,),
        ).fetchall()
        anchors = [r for r in rows if r[3] in ("summary", "pipeline", "delegate")]
        tail_rows = [r for r in rows if r[3] not in ("summary", "pipeline", "delegate")][-tail:]
        ordered = sorted(anchors + tail_rows, key=lambda r: r[0])
        return [
            {"id": r[0], "role": r[1], "content": r[2], "msg_type": r[3], "source": r[4] or "direct",
             "speaker": r[5] or "", "options": _parse_message_options(r[6]),
             "images": _parse_message_images(r[7]), "image_desc": r[8] or "",
             "reasoning_content": r[9] or "", "addressee": r[10] or "",
             "created_at": r[11] or ""}
            for r in ordered
        ]

    @_locked
    def _recent_messages_pyramid(self, conv_id: str) -> list[dict]:
        """层级摘要注入窗口（v1.0 定稿 §3.1/§3.4）——见 get_recent_messages 注释。"""
        _, keep_recent, _, _, _ = _pyramid_cfg(config_var.get())
        limit = DEFAULT_USER_INPUT_LIMIT
        try:
            limit = int(((config_var.get() or {}).get("context") or {}).get("user_input_limit", DEFAULT_USER_INPUT_LIMIT))
        except (TypeError, ValueError):
            limit = DEFAULT_USER_INPUT_LIMIT
        rows = self.conn.execute(
            "SELECT id, role, content, msg_type, source, speaker, options, images, image_desc, COALESCE(reasoning_content, ''), COALESCE(addressee, ''), COALESCE(created_at, '') FROM messages "
            "WHERE conversation_id = ? AND (msg_type IS NULL OR msg_type NOT IN ('internal', 'archived', 'index')) "
            "ORDER BY id",
            (conv_id,),
        ).fetchall()

        def _row(r, content: str | None = None) -> dict:
            return {"id": r[0], "role": r[1], "content": r[2] if content is None else content,
                    "msg_type": r[3], "source": r[4] or "direct", "speaker": r[5] or "",
                    "options": _parse_message_options(r[6]), "images": _parse_message_images(r[7]),
                    "image_desc": r[8] or "", "reasoning_content": r[9] or "",
                    "addressee": r[10] or "", "created_at": r[11] or ""}

        
        user_ids = [r[0] for r in rows if r[1] == "user" and (r[3] is None or r[3] == "normal")]
        win_start = user_ids[-keep_recent] if len(user_ids) >= keep_recent else 0

        out: list[dict] = []
        summary_rows = [r for r in rows if r[3] == "summary"]
        
        by_level: dict[int, list[tuple[list, str]]] = {}
        for r in summary_rows:
            text, meta = _unpack_summary_meta(r[2] or "")
            if meta is None:
                out.append(_row(r, content=text))
            else:
                by_level.setdefault(_safe_int(meta.get("level")), []).append((r, text))
        for level in sorted(by_level):
            for r, text in by_level[level][-1:]:  
                out.append(_row(r, content=text))
        
        for r in rows:
            if r[3] in ("summary",):
                continue  
            if r[3] in ("delegate", "pipeline"):
                out.append(_row(r))
                continue
            if r[0] < win_start:
                continue  
            if r[1] == "user":
                content = r[2] or ""
                
                
                
                if len(content) > limit and r[0] != user_ids[-1]:
                    content = (
                        content[:limit]
                        + f"\n（输入较长已截断，全文 {len(content)} 字符可经 search_history 检索）"
                    )
                out.append(_row(r, content=content))
            elif r[1] == "assistant":
                out.append(_row(r))
            elif r[1] == "tool":
                
                
                
                name = (r[5] or "工具").strip()
                content = r[2] or ""
                out.append(_row(r, content=(
                    f"[tool: {name} 结果约{len(content)}字符"
                    f"（chatId: {str(conv_id)[:8]}…，可经 search_history 检索）]"
                )))
            
        out.sort(key=lambda m: m["id"])
        return out

    def _in_time_range(self, created_at, since: str = "", until: str = "") -> bool:
        """消息 created_at 是否落在 [since, until]（UTC ISO 边界）；无边界 → True。

        v3.87：行时间非法（异常数据）且带边界时判 False——不返回无法定位时间的行。
        """
        if not since and not until:
            return True
        ts = _parse_iso_dt(created_at)
        if ts is None:
            return False
        since_dt = _parse_iso_dt(since) if since else None
        until_dt = _parse_iso_dt(until) if until else None
        if since_dt is not None and ts < since_dt:
            return False
        if until_dt is not None and ts > until_dt:
            return False
        return True

    @_locked
    def search_messages(self, conv_id: str, keyword: str, limit: int = 10,
                        since: str = "", until: str = "") -> list[dict]:
        """按关键字检索会话历史（search_history 工具包装，§5.3）。

        v3.18（§12#56）：检索扩展至 normal + summary + archived 三类（只搜 content
        不含思维链）——压缩归档后旧内容仍可检索（「窗口外即失忆」修复）。
        v3.19 详细设计 17：检索扩展至 index 行——index 行 content 是 JSON，
        做**字段级命中**（拼接 tags+title+keywords 虚拟文本再 LIKE，避免命中
        JSON 键名如 title/version 误返全部 index 行）。
        按时间倒序返回最近命中的 limit 条。

        v3.87（按时间检索）：新增 since/until（UTC ISO 边界串，工具层按本地时间换算）；
        keyword 为空且带时间边界时退化为**纯时窗检索**（normal/archived 原文行按时间
        倒序），使「昨天/上周聊了什么」成为真查询；keyword 与时间边界都缺省 → 空结果。
        时间条件经 SQLite datetime() 归一化比较（解析 ISO 偏移后转 UTC），FTS 与 LIKE
        两条路径、summary / index 行全部生效。返回项补 created_at（UTC ISO 原值），
        工具层负责转本地可读时间。
        """
        kw = (keyword or "").strip()
        since_s = str(since or "").strip()
        until_s = str(until or "").strip()
        if not kw and not since_s and not until_s:
            return []
        limit_n = min(int(limit), 50) if isinstance(limit, int) else 10
        # v3.20（FTS5 优先）：命中全文索引直接按相关性返回；无命中或异常回退下方 LIKE 兜底。
        if kw and self._fts_ok:
            try:
                hits = self._search_messages_fts(conv_id, kw, limit, since_s, until_s)
                if hits:
                    return hits
            except Exception as e:  # noqa: BLE001 - FTS 失败仅告警，回退 LIKE
                logger.warning("search_messages fts 失败回退 LIKE: %s", e)
        try:
            where = ["conversation_id = ?", "msg_type IN ('normal','archived')"]
            params: list = [conv_id]
            if kw:
                where.append("content LIKE ?")
                params.append(f"%{kw}%")
            if since_s:
                where.append("datetime(created_at) >= datetime(?)")
                params.append(since_s)
            if until_s:
                where.append("datetime(created_at) <= datetime(?)")
                params.append(until_s)
            params.append(limit_n)
            rows = self.conn.execute(
                "SELECT id, role, content, msg_type, speaker, COALESCE(created_at, '') FROM messages "
                f"WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?",
                tuple(params),
            ).fetchall()
            sum_rows = self.conn.execute(
                "SELECT id, role, content, msg_type, speaker, COALESCE(created_at, '') FROM messages "
                "WHERE conversation_id = ? AND msg_type = 'summary' ORDER BY id DESC",
                (conv_id,),
            ).fetchall()
            kw_lower = kw.lower()
            for r in sum_rows:
                text, _ = _unpack_summary_meta(r[2] or "")
                if kw and kw_lower not in text.lower():
                    continue
                if not self._in_time_range(r[5], since_s, until_s):
                    continue
                rows.append((r[0], r[1], text, r[3], r[4], r[5]))
            index_rows = []
            enabled, _, _ = _fold_index_cfg(config_var.get())
            if enabled:
                index_rows = self.conn.execute(
                    "SELECT id, role, content, msg_type, speaker, COALESCE(created_at, '') FROM messages "
                    "WHERE conversation_id = ? AND msg_type = 'index' "
                    "ORDER BY id DESC",
                    (conv_id,),
                ).fetchall()
            index_hits = []
            for r in index_rows:
                if not self._in_time_range(r[5], since_s, until_s):
                    continue
                try:
                    data = json.loads(r[2])
                except Exception:
                    continue
                if kw:
                    virtual = " ".join(data.get("tags") or [])
                    for s in data.get("sections") or []:
                        virtual += " " + (s.get("title") or "")
                        virtual += " " + " ".join(s.get("keywords") or [])
                    if kw_lower not in virtual.lower():
                        continue
                index_hits.append(r)
                if len(index_hits) >= limit_n:
                    break
            all_rows = list(rows) + index_hits
            all_rows.sort(key=lambda r: -r[0])
            all_rows = all_rows[:limit_n]
        except Exception:
            return []
        return [
            {"id": r[0], "role": r[1], "content": r[2], "msg_type": r[3],
             "speaker": r[4] or "", "created_at": r[5] or ""}
            for r in all_rows
        ]

    @_locked
    def _search_messages_fts(self, conv_id: str, keyword: str, limit: int = 10,
                             since: str = "", until: str = "") -> list[dict]:
        """FTS5 优先检索（v3.20）：message_fts MATCH 命中按 bm25 相关性排序，字段与 LIKE 路径一致。

        仅当 self._fts_ok 为 True 时由 search_messages 调用；查询词转义为 FTS 短语后 MATCH。
        v3.87：新增 since/until 时间过滤（UTC ISO 边界串，SQLite datetime() 归一化比较），
        返回项补 created_at。
        """
        q = (keyword or "").strip()
        if not q:
            return []
        escaped = q.replace('"', '""')
        limit_n = min(int(limit), 50) if isinstance(limit, int) else 10
        where = [
            "message_fts MATCH ?",
            "m.conversation_id = ?",
            "m.msg_type IN ('normal','archived')",
        ]
        params: list = [f'"{escaped}"', conv_id]
        if since:
            where.append("datetime(m.created_at) >= datetime(?)")
            params.append(since)
        if until:
            where.append("datetime(m.created_at) <= datetime(?)")
            params.append(until)
        params.append(limit_n)
        rows = self.conn.execute(
            "SELECT m.id, m.role, m.content, m.msg_type, m.speaker, COALESCE(m.created_at, '') "
            "FROM message_fts JOIN messages m ON message_fts.rowid = m.id "
            f"WHERE {' AND '.join(where)} "
            "ORDER BY bm25(message_fts) LIMIT ?",
            tuple(params),
        ).fetchall()
        out: list[dict] = []
        for r in rows:
            if hasattr(r, "keys"):
                out.append({"id": r["id"], "role": r["role"], "content": r["content"],
                            "msg_type": r["msg_type"], "speaker": r["speaker"] or "",
                            "created_at": r["created_at"] or ""})
            else:
                out.append({"id": r[0], "role": r[1], "content": r[2],
                            "msg_type": r[3], "speaker": r[4] or "",
                            "created_at": r[5] or ""})
        return out

    @_locked
    def get_message_by_id(self, conv_id: str, msg_id: int) -> dict | None:
        """按会话 + 消息主键精确取单条消息原文（search_history msg_id 模式）。

        v3.87：返回项补 created_at，供工具层展示本地时间。
        v3.95：返回项补 images（该消息附带的图片），供 vision_analyze 按 msg_id 取图。
        """
        if not conv_id or msg_id is None:
            return None
        try:
            mid = int(msg_id)
        except (TypeError, ValueError):
            return None
        r = self.conn.execute(
            "SELECT id, role, content, msg_type, speaker, COALESCE(created_at, ''), images FROM messages "
            "WHERE conversation_id = ? AND id = ?",
            (conv_id, mid),
        ).fetchone()
        if not r:
            return None
        content = r[2] or ""
        if r[3] == "summary":
            content, _ = _unpack_summary_meta(content)
        return {"id": r[0], "role": r[1], "content": content, "msg_type": r[3],
                "speaker": r[4] or "", "created_at": r[5] or "",
                "images": _parse_message_images(r[6])}

    @_locked
    def add_message(self, conv_id: str, role: str, content: str, msg_type: str = "normal", source: str = "direct", speaker: str = "", options: list | None = None, images: list | None = None, attachments: list | None = None, reasoning_content: str = "", turn_duration_ms: int | None = None, client_msg_id: str = "", addressee: str = "", videos: list | None = None):
        now = datetime.now(timezone.utc).isoformat()
        if content and role in ("assistant", "system"):
            content = strip_injected_blocks(content)
        
        opts_json = ""
        if options:
            cleaned = [str(o).strip() for o in options if o and str(o).strip()]
            if cleaned:
                opts_json = json.dumps(cleaned, ensure_ascii=False)
        
        imgs_json = ""
        if images:
            cleaned = [str(i) for i in images if i and str(i).strip()]
            if cleaned:
                imgs_json = json.dumps(cleaned, ensure_ascii=False)
        
        atts_json = ""
        if attachments:
            atts: list = []
            for a in attachments:
                if isinstance(a, dict):
                    path = str(a.get("path") or "").strip()
                    if not path:
                        continue
                    atts.append({"name": str(a.get("name") or "").strip() or os.path.basename(path), "path": path})
                elif a and str(a).strip():
                    path = str(a).strip()
                    atts.append({"name": os.path.basename(path), "path": path})
            if atts:
                atts_json = json.dumps(atts, ensure_ascii=False)

        vids_json = ""
        if videos:
            cleaned = [str(v) for v in videos if v and str(v).strip()]
            if cleaned:
                vids_json = json.dumps(cleaned, ensure_ascii=False)
        
        
        try:
            cursor = self.conn.execute(
                "INSERT INTO messages (conversation_id, role, content, msg_type, source, speaker, options, images, videos, attachments, reasoning_content, turn_duration_ms, client_msg_id, addressee, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (conv_id, role, content, msg_type, source, speaker, opts_json, imgs_json, vids_json, atts_json, reasoning_content or "", turn_duration_ms, str(client_msg_id or "").strip(), str(addressee or "").strip(), now),
            )
            self.conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?",
                (now, conv_id),
            )
            self.conn.commit()
        except sqlite3.IntegrityError:
            self.conn.rollback()
            return None
        return cursor.lastrowid

    @_locked
    def delete_message_by_client_id(self, conv_id: str, client_msg_id: str) -> int:
        """按 client_msg_id 删除单条消息（发送失败撤回/重发用），连带紧随其后的 interrupted 失败提示。"""
        cid = str(client_msg_id or "").strip()
        if not conv_id or not cid:
            return 0
        rows = self.conn.execute(
            "SELECT id FROM messages WHERE conversation_id = ? AND client_msg_id = ?",
            (conv_id, cid),
        ).fetchall()
        if not rows:
            return 0
        ids = [r[0] for r in rows]
        nxt = self.conn.execute(
            "SELECT id, role, msg_type FROM messages WHERE conversation_id = ? AND id > ? ORDER BY id ASC LIMIT 1",
            (conv_id, max(ids)),
        ).fetchone()
        if nxt and nxt[1] == "assistant" and nxt[2] == "interrupted":
            ids.append(nxt[0])
        ph = ",".join("?" for _ in ids)
        self.conn.execute(f"DELETE FROM messages WHERE id IN ({ph})", ids)
        try:
            self.conn.execute(f"DELETE FROM message_fts WHERE rowid IN ({ph})", ids)
        except Exception:
            pass
        self.conn.commit()
        return len(ids)

    @_locked
    def upsert_draft_message(self, conv_id: str, content: str, reasoning_content: str = "", speaker: str = "", client_msg_id: str = "") -> int | None:
        now = datetime.now(timezone.utc).isoformat()
        if content:
            content = strip_injected_blocks(content)
        cid = str(client_msg_id or "").strip()
        row = self.conn.execute(
            "SELECT id FROM messages WHERE conversation_id = ? AND msg_type = 'draft' ORDER BY id DESC LIMIT 1",
            (conv_id,),
        ).fetchone()
        if row:
            sets = ["content = ?", "reasoning_content = ?", "speaker = COALESCE(NULLIF(?, ''), speaker)", "created_at = ?"]
            args: list = [content or "", reasoning_content or "", speaker or "", now]
            if cid:
                sets.append("client_msg_id = ?")
                args.append(cid)
            args.append(row[0])
            self.conn.execute(f"UPDATE messages SET {', '.join(sets)} WHERE id = ?", args)
            self.conn.commit()
            return row[0]
        try:
            cursor = self.conn.execute(
                "INSERT INTO messages (conversation_id, role, content, msg_type, source, speaker, reasoning_content, client_msg_id, created_at) "
                "VALUES (?, 'assistant', ?, 'draft', 'direct', ?, ?, ?, ?)",
                (conv_id, content or "", speaker or "", reasoning_content or "", cid, now),
            )
            self.conn.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conv_id)
            )
            self.conn.commit()
        except sqlite3.IntegrityError:
            self.conn.rollback()
            return None
        return cursor.lastrowid

    @_locked
    def finalize_draft_message(self, msg_id: int, content: str, reasoning_content: str = "", msg_type: str = "normal", images: list | None = None, turn_duration_ms: int | None = None, videos: list | None = None) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        if content:
            content = strip_injected_blocks(content)
        sets = ["content = ?", "reasoning_content = ?", "msg_type = ?"]
        args: list = [content or "", reasoning_content or "", msg_type]
        if images is not None:
            cleaned = [str(i) for i in images if i and str(i).strip()]
            sets.append("images = ?")
            args.append(json.dumps(cleaned, ensure_ascii=False) if cleaned else "")
        if videos is not None:
            cleaned = [str(v) for v in videos if v and str(v).strip()]
            sets.append("videos = ?")
            args.append(json.dumps(cleaned, ensure_ascii=False) if cleaned else "")
        if turn_duration_ms is not None:
            sets.append("turn_duration_ms = ?")
            args.append(turn_duration_ms)
        sets.append("created_at = ?")
        args.append(now)
        args.append(msg_id)
        cursor = self.conn.execute(
            f"UPDATE messages SET {', '.join(sets)} WHERE id = ? AND msg_type = 'draft'", args
        )
        if cursor.rowcount == 0:
            self.conn.commit()
            return False
        try:
            self.conn.execute("DELETE FROM message_fts WHERE rowid = ?", (msg_id,))
            if (content or "").strip():
                self.conn.execute(
                    "INSERT INTO message_fts(rowid, content) VALUES (?, ?)", (msg_id, content)
                )
        except sqlite3.Error:
            pass
        self.conn.commit()
        return True

    @_locked
    def update_message_image_desc(self, msg_id: int, desc: str) -> None:
        """回写图片识别结果描述（美食家识图后落库，供后续轮次组装时拼接）。"""
        if not msg_id or not desc:
            return
        try:
            self.conn.execute(
                "UPDATE messages SET image_desc = ? WHERE id = ?",
                (desc[:4000], msg_id),
            )
            self.conn.commit()
        except sqlite3.IntegrityError:
            self.conn.rollback()

    def _compress_lock(self, conv_id: str) -> asyncio.Lock:
        """返回该会话的压缩锁（per-conversation，懒创建）。

        压缩跨 await（LLM 摘要），同一会话并发压缩会互相覆盖丢历史；
        不同会话可并行压缩，互不阻塞。
        """
        lock = self._compress_locks.get(conv_id)
        if lock is None:
            lock = asyncio.Lock()
            self._compress_locks[conv_id] = lock
        return lock

    async def _auto_compress_eligible(self, conv_id: str) -> bool:
        """自动压缩资格（§5.4 v3.13 双触发，谁先达到谁触发）：
        A. 对话轮数（user 提问计数）≥ compress_turns（默认 6 轮）；
        B. 沟通内容（正文 + 用户输入，**不含思维链**，normal/summary 消息）> max_context_tokens × compress_ratio
           （默认 600K × 50% = 300K token）。
        v3.73：触发线丢弃思维链——DeepSeek 思考模式思维链一轮可达上万 token，
        计入后压缩过早触发、正文过早归档（用户侧表现为「大模型遗忘」）。思维链
        不进摘要也不影响触发，正文保留更久。
        三参数均走 config context 段（compress_turns / compress_ratio / max_context_tokens），
        非法值回退默认。计算失败（会话不存在/异常）→ False：不主动压缩，宁等手动。
        """
        try:
            with self.conn_lock:
                rows = self.conn.execute(
                    "SELECT content, COALESCE(reasoning_content, '') FROM messages WHERE conversation_id = ? AND msg_type IN ('normal', 'summary', 'reading')",
                    (conv_id,),
                ).fetchall()
                user_cnt = self.conn.execute(
                    "SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND role = 'user' AND msg_type = 'normal'",
                    (conv_id,),
                ).fetchone()[0]
            used = sum(_estimate_tokens(r[0] or "") for r in rows)
            turns, ratio, max_tokens = _context_compress_cfg(config_var.get())
            return user_cnt >= turns or used > max_tokens * ratio
        except Exception:
            return False

    async def compress_if_needed(self, conv_id: str) -> str | None:
        async with self._compress_lock(conv_id):
            """自动压缩（上下文比例 > 压缩阈值触发，见 _auto_compress_eligible）。返回摘要文本，未触发返回 None。

            v3.19（详细设计 06 §3.4）：折叠区划分统一改用 `_partition_fold`——
            user 原话永不压（P1）+ 已有摘要不重折叠（P5）+ 最近 N 轮原文保留。
            v1.0 层级摘要：summary_pyramid=on 时分叉到金字塔压缩核心
            （stride 分批块摘要 + 水位推进，替换整段折叠路径）。
            """
            if _pyramid_cfg(config_var.get())[0]:
                return await self._pyramid_compress(conv_id, forced=False)
            if not await self._auto_compress_eligible(conv_id):
                return None

            turns, _, _ = _context_compress_cfg(config_var.get())
            
            with self.conn_lock:
                rows = self.conn.execute(
                    "SELECT id, role, content, msg_type, COALESCE(reasoning_content, '') FROM messages "
                    "WHERE conversation_id = ? AND msg_type IN ('normal', 'summary', 'reading') ORDER BY id",
                    (conv_id,),
                ).fetchall()
            msgs = [
                {"id": r[0], "role": r[1], "content": r[2], "msg_type": r[3], "reasoning_content": r[4]}
                for r in rows
            ]
            kept, fold = self._partition_fold(msgs, turns)
            if not fold:
                return None

            summary_input, old_summaries = self._fold_summary_input(fold, kept, msgs, config_var.get())

            summary = await self._call_summarizer(summary_input)

            
            
            
            
            
            
            with self.conn_lock:
                fold_ids = [m["id"] for m in fold]
                self._archive_messages(fold_ids)
                self.conn.execute(
                    "INSERT INTO messages (conversation_id, role, content, msg_type, source, speaker, created_at) "
                    "VALUES (?, 'system', ?, 'summary', 'direct', '', ?)",
                    (conv_id, summary, datetime.now(timezone.utc).isoformat()),
                )
                if old_summaries:
                    old_ids = [m["id"] for m in old_summaries]
                    old_ph = ",".join("?" for _ in old_ids)
                    self.conn.execute(f"DELETE FROM messages WHERE id IN ({old_ph})", old_ids)
                
                self.conn.execute(
                    "UPDATE conversations SET last_compress_id = ? WHERE id = ?",
                    (msgs[-1]["id"], conv_id),
                )
                
                self._build_and_store_index(conv_id, summary, fold, "normal", config_var.get())
                self.conn.commit()
            try:
                await self._run_compress_hooks(conv_id, fold)
            except Exception as e:  # noqa: BLE001
                logger.warning("fact 候选提取失败（不阻塞压缩）: %s", e)
            return summary

    async def force_compress(self, conv_id: str) -> str | None:
        async with self._compress_lock(conv_id):
            """用户主动触发的强制压缩，忽略阈值直接执行（保留最近 compress_turns 轮）。
            返回摘要文本，未压缩返回 None。

            v3.19（详细设计 06 §3.4/§5.2）：折叠区划分统一改用 `_partition_fold`；
            事件驱动（探索阶段归档锚点），不受压缩防抖暂停限制（不读写 compress_consecutive）。
            v1.0 层级摘要：summary_pyramid=on 时走金字塔压缩核心（forced=True：
            忽略触发线/最小压缩间隔，可压轮数 ≥1 即压）。
            """
            if _pyramid_cfg(config_var.get())[0]:
                return await self._pyramid_compress(conv_id, forced=True)
            
            with self.conn_lock:
                rows = self.conn.execute(
                    "SELECT id, role, content, msg_type, COALESCE(reasoning_content, '') FROM messages "
                    "WHERE conversation_id = ? AND msg_type IN ('normal', 'summary', 'reading') ORDER BY id",
                    (conv_id,),
                ).fetchall()
            msgs = [
                {"id": r[0], "role": r[1], "content": r[2], "msg_type": r[3], "reasoning_content": r[4]}
                for r in rows
            ]

            if len(msgs) <= 2:
                return None  

            turns, _, _ = _context_compress_cfg(config_var.get())
            kept, fold = self._partition_fold(msgs, turns)
            if not fold:
                return None

            summary_input, old_summaries = self._fold_summary_input(fold, kept, msgs, config_var.get())

            summary = await self._call_summarizer(summary_input)

            
            
            
            
            
            
            with self.conn_lock:
                fold_ids = [m["id"] for m in fold]
                self._archive_messages(fold_ids)
                self.conn.execute(
                    "INSERT INTO messages (conversation_id, role, content, msg_type, source, speaker, created_at) "
                    "VALUES (?, 'system', ?, 'summary', 'direct', '', ?)",
                    (conv_id, summary, datetime.now(timezone.utc).isoformat()),
                )
                if old_summaries:
                    old_ids = [m["id"] for m in old_summaries]
                    old_ph = ",".join("?" for _ in old_ids)
                    self.conn.execute(f"DELETE FROM messages WHERE id IN ({old_ph})", old_ids)
                
                
                self.conn.execute(
                    "UPDATE conversations SET last_compress_id = ? WHERE id = ?",
                    (msgs[-1]["id"], conv_id),
                )
                
                self._build_and_store_index(conv_id, summary, fold, "normal", config_var.get())
                self.conn.commit()
            try:
                await self._run_compress_hooks(conv_id, fold)
            except Exception as e:  # noqa: BLE001
                logger.warning("fact 候选提取失败（不阻塞压缩）: %s", e)
            return summary

    

    async def _pyramid_merge_check(self, conv_id: str, merge_factor: int) -> None:
        """摘要金字塔上层合并：某层累积到 merge_factor 段 → 调 merge LLM 合成
        1 段上层摘要（覆盖 N×stride 轮），被合并的 N 段行 DELETE（已并入上层）。

        循环直到无层满（上层合并可能让更高层再满）。合并失败（LLM 异常且机械
        降级也异常）→ 保持 N 段并列注入，不阻塞压缩主流程。
        摘要行 content 经 _unpack_summary_meta 剥离元数据；存量无元数据锚点不参与。
        """
        try:
            while True:
                with self.conn_lock:
                    rows = self.conn.execute(
                        "SELECT id, content FROM messages WHERE conversation_id = ? AND msg_type = 'summary' ORDER BY id",
                        (conv_id,),
                    ).fetchall()
                by_level: dict[int, list[tuple[int, str, dict]]] = {}
                for r in rows:
                    text, meta = _unpack_summary_meta(r[1] or "")
                    if meta is None:
                        continue  
                    level = _safe_int(meta.get("level"))
                    by_level.setdefault(level, []).append((r[0], text, meta))
                target = None
                for level in sorted(by_level):
                    if len(by_level[level]) >= merge_factor:
                        target = level
                        break
                if target is None:
                    return
                
                
                segs = by_level[target][:merge_factor]
                merge_input = [{"role": "system", "content": t} for _, t, _ in segs]
                merged_text = await self._call_pyramid_summarizer(merge_input, style="merge")
                
                covers = sum(_safe_int(m.get("covers_turns")) for _, _, m in segs)
                turn_ranges = []
                for _, _, m in segs:
                    t = m.get("turns")
                    if isinstance(t, (list, tuple)) and len(t) >= 2:
                        turn_ranges.append((_safe_int(t[0]), _safe_int(t[1])))
                meta = {
                    "level": target + 1,
                    "covers_turns": covers,
                    "turns": [min(a for a, _ in turn_ranges), max(b for _, b in turn_ranges)]
                    if turn_ranges else [0, 0],
                }
                with self.conn_lock:
                    seg_ids = [sid for sid, _, _ in segs]
                    ph = ",".join("?" for _ in seg_ids)
                    self.conn.execute(f"DELETE FROM messages WHERE id IN ({ph})", seg_ids)
                    self.conn.execute(
                        "INSERT INTO messages (conversation_id, role, content, msg_type, source, speaker, created_at) "
                        "VALUES (?, 'system', ?, 'summary', 'direct', '', ?)",
                        (conv_id, _pack_summary_meta(merged_text, meta),
                         datetime.now(timezone.utc).isoformat()),
                    )
                    self.conn.commit()
        except Exception:
            
            try:
                self.conn.rollback()
            except Exception:
                pass

    async def _pyramid_compress(self, conv_id: str, *, forced: bool = False) -> str | None:
        """层级摘要压缩核心（v1.0 定稿 §3.2）：stride 分批块摘要 + 水位推进。

        调用方须已持有 `_compress_lock(conv_id)`。语义：
        - 自动（forced=False）：A 轮数 ≥ compress_turns / B 沟通内容 token >
          max_context_tokens × compress_ratio 谁先到谁触发；距上次自动压缩 <
          compress_stride 轮（最小压缩间隔）跳过；可压轮数不足 stride 不压（攒够再压）；
        - 手动（forced=True）：忽略触发线/间隔，可压轮数 ≥1 即压（partial 批也压）；
        - 压一批 = 从保留窗口（最近 keep_recent_turns 轮）边界往前取最旧 stride 轮
          （user 提问计数）→ 块摘要（摘要 LLM，失败机械降级）→ 原文行 UPDATE
          archived → 插入 level=0 摘要行（文本 + JSON 元数据）→ 推进
          compress_watermark + pyramid_level0_count → 满 merge_factor 段时金字塔合并；
        - 循环：压一批后重算沟通内容，仍超安全线（max_context_tokens ×
          compress_safe_ratio）则再压一批，直到达标或无更多可压；
        - 幂等：compress_watermark 记录已压轮数，重复触发不重复压；last_compress_id
          记录压缩点（无新消息跳过 + 最小压缩间隔计数用）。
        返回最后一批块摘要文本（未压缩返回 None）。
        """
        enabled, keep_recent, stride, safe_ratio, merge_factor = _pyramid_cfg(config_var.get())
        if not enabled:
            return None  
        turns_cfg, ratio_cfg, max_tokens = _context_compress_cfg(config_var.get())
        safe_line = max_tokens * safe_ratio

        
        with self.conn_lock:
            row = self.conn.execute(
                "SELECT last_compress_id, compress_watermark, pyramid_level0_count "
                "FROM conversations WHERE id = ?",
                (conv_id,),
            ).fetchone()
            if row is None:
                return None
            last_compress_id = int(row[0] or 0)
            watermark = int(row[1] or 0)
            level0_count = int(row[2] or 0)
            rows = self.conn.execute(
                "SELECT id, role, content, msg_type, speaker, COALESCE(reasoning_content, '') "
                "FROM messages WHERE conversation_id = ? AND msg_type IN ('normal', 'summary', 'reading') "
                "ORDER BY id",
                (conv_id,),
            ).fetchall()
            
            
            all_user_ids = [r[0] for r in self.conn.execute(
                "SELECT id FROM messages WHERE conversation_id = ? AND role = 'user' "
                "AND (msg_type IS NULL OR msg_type IN ('normal', 'archived')) ORDER BY id",
                (conv_id,),
            ).fetchall()]
        msgs = [
            {"id": r[0], "role": r[1], "content": r[2] or "", "msg_type": r[3],
             "speaker": r[4] or "", "reasoning_content": r[5]}
            for r in rows
        ]
        if not msgs:
            return None

        total_turns = len(all_user_ids)

        if not forced:
            
            if msgs[-1]["id"] <= last_compress_id:
                return None
            
            # v3.73：触发线不含思维链（见 _auto_compress_eligible 注释）
            used = sum(
                _estimate_tokens(m["content"] or "")
                for m in msgs if m["msg_type"] in ("normal", "summary", "reading")
            )
            b_exceed = used > max_tokens * ratio_cfg
            if not (total_turns >= turns_cfg or b_exceed):
                return None
            
            
            
            
            since = sum(1 for uid in all_user_ids if uid > last_compress_id)
            if since < stride and not b_exceed:
                return None
        else:
            b_exceed = True  

        
        compressible = max(0, total_turns - keep_recent - watermark)
        
        
        if not forced and compressible < stride and not b_exceed:
            return None
        if forced and compressible < 1:
            return None

        last_block = None
        compressed = False
        while True:
            
            with self.conn_lock:
                rows = self.conn.execute(
                    "SELECT id, role, content, msg_type, speaker, COALESCE(reasoning_content, '') "
                    "FROM messages WHERE conversation_id = ? AND msg_type IN ('normal', 'summary', 'reading') "
                    "ORDER BY id",
                    (conv_id,),
                ).fetchall()
                row = self.conn.execute(
                    "SELECT compress_watermark, pyramid_level0_count FROM conversations WHERE id = ?",
                    (conv_id,),
                ).fetchone()
                watermark = int(row[0] or 0) if row else 0
                level0_count = int(row[1] or 0) if row else 0
                all_user_ids = [r[0] for r in self.conn.execute(
                    "SELECT id FROM messages WHERE conversation_id = ? AND role = 'user' "
                    "AND (msg_type IS NULL OR msg_type IN ('normal', 'archived')) ORDER BY id",
                    (conv_id,),
                ).fetchall()]
            msgs = [
                {"id": r[0], "role": r[1], "content": r[2] or "", "msg_type": r[3],
                 "speaker": r[4] or "", "reasoning_content": r[5]}
                for r in rows
            ]
            total_turns = len(all_user_ids)
            compressible = max(0, total_turns - keep_recent - watermark)
            
            
            min_batch = 1 if (forced or b_exceed) else stride
            if compressible < min_batch:
                break
            batch_len = min(stride, compressible)
            start_turn = watermark + 1  
            
            
            batch_start_id = all_user_ids[watermark]
            batch_end_id = all_user_ids[watermark + batch_len]
            batch_msgs = [m for m in msgs if batch_start_id <= m["id"] < batch_end_id]
            batch_msgs = [m for m in batch_msgs if m["msg_type"] != "summary"]  

            
            
            block_input: list[dict] = []
            for m in batch_msgs:
                content = (m["content"] or "").strip()
                if m["role"] == "assistant" and content:
                    block_input.append({"role": "assistant", "content": content})
                elif m["role"] == "tool":
                    name = (m["speaker"] or "工具").strip()
                    block_input.append(
                        {"role": "tool",
                         "content": f"[tool: {name} 结果约{len(content)}字符]"}
                    )
                elif m["role"] == "user" and content:
                    block_input.append({"role": "user", "content": content})
            if not block_input:
                
                block_input = [{"role": "system", "content": "（本批无可压缩文本内容）"}]

            summary_text = await self._call_pyramid_summarizer(block_input, style="block")

            meta = {
                "level": 0,
                "covers_turns": batch_len,
                "turns": [start_turn, start_turn + batch_len - 1],
            }
            with self.conn_lock:
                self._archive_messages([m["id"] for m in batch_msgs])
                self.conn.execute(
                    "INSERT INTO messages (conversation_id, role, content, msg_type, source, speaker, created_at) "
                    "VALUES (?, 'system', ?, 'summary', 'direct', '', ?)",
                    (conv_id, _pack_summary_meta(summary_text, meta),
                     datetime.now(timezone.utc).isoformat()),
                )
                self.conn.execute(
                    "UPDATE conversations SET compress_watermark = ?, pyramid_level0_count = ?, "
                    "last_compress_id = ? WHERE id = ?",
                    (watermark + batch_len, level0_count + 1, msgs[-1]["id"], conv_id),
                )
                self.conn.commit()
            try:
                await self._run_compress_hooks(conv_id, batch_msgs)
            except Exception as e:  # noqa: BLE001
                logger.warning("fact 候选提取失败（不阻塞压缩）: %s", e)
            last_block = summary_text
            compressed = True

            
            await self._pyramid_merge_check(conv_id, merge_factor)

            
            with self.conn_lock:
                rows2 = self.conn.execute(
                    "SELECT content, COALESCE(reasoning_content, '') FROM messages "
                    "WHERE conversation_id = ? AND msg_type IN ('normal', 'summary', 'reading')",
                    (conv_id,),
                ).fetchall()
            used = sum(_estimate_tokens(r[0] or "") for r in rows2)
            if used <= safe_line:
                break
        return last_block if compressed else None

    async def compress_after_turn(self, conv_id: str) -> str | None:
        async with self._compress_lock(conv_id):
            """turn 后压缩（§5.4 v3.13 双触发）：A 对话轮数满 / B 沟通内容占比超，谁先达到谁触发
            （config context.compress_turns / compress_ratio / max_context_tokens，非法值回退默认）。

            压缩动作（v3.19 详细设计 06 §3.4）：折叠区划分统一改用 `_partition_fold`——
            user 原话永不压（P1）+ 已有摘要不重折叠（P5）+ 最近 N 轮原文保留（N = compress_turns，
            按 user 提问计数），更早的 assistant/tool 原文 → 行内归档（UPDATE msg_type='archived'
            全留，v3.18 §12#56），并入单条总摘要（旧摘要合并，永不堆叠）。
            压后重算沟通内容，若仍超 B 阈值（C×B）→ 保留轮数逐级递减（N-1 → N-2 → …）继续压，
            直到达标或无可压。本次压缩结束即重置——下次触发仍从 compress_turns 开始。

            防抖（v3.19 §5.2）：`conversations.compress_consecutive` 连续实际压缩 ≥
            `compress_pause_limit` → 暂停自动压缩（直接返回 None）；某轮未压缩（低于触发线/
            无可压）→ 清零复位。手动 force_compress / 深度折叠不受限。

            幂等：以 conversations.last_compress_id 记录水位，自上次压缩后无新 normal 消息时跳过，
            避免同一轮内"阶段递进压缩 + turn 后压缩"重复执行。
            返回摘要文本，未压缩/暂停返回 None。

            v1.0 层级摘要（记忆与上下文管理机制设计）：summary_pyramid=on 时分叉到
            金字塔压缩核心 `_pyramid_compress`（stride 分批块摘要 + compress_watermark
            幂等 + 最小压缩间隔），旧整段折叠路径仅在 summary_pyramid=off 时保留。
            """
            if _pyramid_cfg(config_var.get())[0]:
                return await self._pyramid_compress(conv_id, forced=False)
            
            with self.conn_lock:
                row = self.conn.execute(
                    "SELECT last_compress_id, compress_consecutive FROM conversations WHERE id = ?", (conv_id,)
                ).fetchone()
                last_compress_id = row[0] if row else 0
                compress_consecutive = row[1] if row else 0

                rows = self.conn.execute(
                    "SELECT id, role, content, msg_type, COALESCE(reasoning_content, '') FROM messages "
                    "WHERE conversation_id = ? AND msg_type IN ('normal', 'summary', 'reading') ORDER BY id",
                    (conv_id,),
                ).fetchall()
            msgs = [
                {"id": r[0], "role": r[1], "content": r[2], "msg_type": r[3], "reasoning_content": r[4]}
                for r in rows
            ]

            def _reset_consecutive() -> None:
                """未压缩路径：清零防抖计数（低于触发线/无可压 → 复位）。"""
                try:
                    with self.conn_lock:
                        self.conn.execute(
                            "UPDATE conversations SET compress_consecutive = 0 WHERE id = ?", (conv_id,)
                        )
                        self.conn.commit()
                except Exception:
                    pass

            if len(msgs) < MIN_COMPRESS_MESSAGES:
                _reset_consecutive()
                return None  
            if msgs[-1]["id"] <= last_compress_id:
                _reset_consecutive()
                return None  
            if not await self._auto_compress_eligible(conv_id):
                _reset_consecutive()
                return None  

            
            pause_limit = DEFAULT_COMPRESS_PAUSE_LIMIT
            try:
                pause_limit = int(((config_var.get() or {}).get("context") or {}).get("compress_pause_limit", DEFAULT_COMPRESS_PAUSE_LIMIT))
            except (TypeError, ValueError):
                pass
            if compress_consecutive >= pause_limit:
                return None  

            turns, ratio, max_tokens = _context_compress_cfg(config_var.get())
            last_summary = None
            compressed = False
            
            
            collected_fold: list[dict] = []
            collected_indexes: list[dict] = []
            while turns >= 1:
                
                with self.conn_lock:
                    rows = self.conn.execute(
                        "SELECT id, role, content, msg_type, COALESCE(reasoning_content, '') FROM messages "
                        "WHERE conversation_id = ? AND msg_type IN ('normal', 'summary', 'reading') ORDER BY id",
                        (conv_id,),
                    ).fetchall()
                msgs = [
                    {"id": r[0], "role": r[1], "content": r[2], "msg_type": r[3], "reasoning_content": r[4]}
                    for r in rows
                ]
                kept, fold = self._partition_fold(msgs, turns)
                if not fold:
                    break  

                summary_input, old_summaries = self._fold_summary_input(fold, kept, msgs, config_var.get())

                
                
                summary = await self._call_summarizer(summary_input)

                
                
                
                
                with self.conn_lock:
                    fold_ids = [m["id"] for m in fold]
                    self._archive_messages(fold_ids)
                    cur = self.conn.execute(
                        "INSERT INTO messages (conversation_id, role, content, msg_type, source, speaker, created_at) "
                        "VALUES (?, 'system', ?, 'summary', 'direct', '', ?)",
                        (conv_id, summary, datetime.now(timezone.utc).isoformat()),
                    )
                    summary_row_id = cur.lastrowid
                    if old_summaries:
                        old_ids = [m["id"] for m in old_summaries]
                        old_ph = ",".join("?" for _ in old_ids)
                        self.conn.execute(f"DELETE FROM messages WHERE id IN ({old_ph})", old_ids)
                    
                    self.conn.execute(
                        "UPDATE conversations SET last_compress_id = ? WHERE id = ?",
                        (msgs[-1]["id"], conv_id),
                    )
                    self.conn.commit()
                try:
                    await self._run_compress_hooks(conv_id, fold)
                except Exception as e:  # noqa: BLE001
                    logger.warning("fact 候选提取失败（不阻塞压缩）: %s", e)
                last_summary = summary
                compressed = True
                
                
                collected_fold.extend(fold)
                idx = self._parse_fold_index(summary, fold, "normal", config_var.get())
                if idx is not None:
                    idx["_summary_row_id"] = summary_row_id
                    collected_indexes.append(idx)

                
                with self.conn_lock:
                    rows2 = self.conn.execute(
                        "SELECT content, COALESCE(reasoning_content, '') FROM messages WHERE conversation_id = ? AND msg_type IN ('normal', 'summary')",
                        (conv_id,),
                    ).fetchall()
                used = sum(_estimate_tokens(r[0] or "") for r in rows2)
                if used <= max_tokens * ratio:
                    break  
                turns -= 1  

            
            if compressed and collected_fold:
                enabled, max_tags, max_sections = _fold_index_cfg(config_var.get())
                if enabled:
                    if collected_indexes:
                        
                        
                        tag_freq: dict[str, int] = {}
                        for idx in collected_indexes:
                            for t in idx.get("tags") or []:
                                tag_freq[t] = tag_freq.get(t, 0) + 1
                        all_tags = [t for t, _ in sorted(tag_freq.items(), key=lambda x: -x[1])[:max_tags]]
                        merged_sections: list[dict] = []
                        sid = 0
                        for idx in collected_indexes:
                            sum_id = idx.pop("_summary_row_id", None)
                            for s in idx.get("sections") or []:
                                sid += 1
                                sec = {
                                    "id": sid,
                                    "title": s.get("title", ""),
                                    "hint": s.get("hint", ""),
                                    "keywords": s.get("keywords", []),
                                    "msg_ids": s.get("msg_ids", []),
                                }
                                
                                
                                if sum_id is not None:
                                    sec["summary_msg_id"] = sum_id
                                merged_sections.append(sec)
                        merged_sections = merged_sections[:max_sections]
                        merged_index = {
                            "version": self._INDEX_VERSION,
                            "style": "normal",
                            "generated_at": datetime.now(timezone.utc).isoformat(),
                            "fallback": False,
                            "tags": all_tags,
                            "sections": merged_sections,
                        }
                    else:
                        
                        merged_index = self._heuristic_fold_index(
                            collected_fold, "normal", config_var.get()
                        )
                    self._scan_index_pollution(merged_index)
                    with self.conn_lock:
                        self._store_index_row(conv_id, merged_index)
                        self.conn.commit()

            
            with self.conn_lock:
                self.conn.execute(
                    "UPDATE conversations SET compress_consecutive = ? WHERE id = ?",
                    (compress_consecutive + 1 if compressed else 0, conv_id),
                )
                self.conn.commit()
            return last_summary

    def _partition_fold(self, msgs: list[dict], keep_recent: int) -> tuple[list[dict], list[dict]]:
        """折叠区划分（v3.19 详细设计 06 §3.4，原则 P1/P4/P5）。

        kept = 全部 role='user' 且 msg_type='normal' 的行（P1 用户原话永不压）
             + 全部 msg_type='summary' 的行（P5 已有摘要永不再次折叠）
             + 最近 keep_recent 轮的 assistant/tool 原文（保留最近 N 轮语义）
        fold = 其余（更早的 assistant 轮次 + tool 结果 + 其他 system/reading）

        keep_recent：保留的最近轮数（按 user 提问计数，从后往前第 N 个 user 起保留
        其后的 assistant/tool；user 不足 N 轮时全保留无可折叠）。
        调用方须持有 conn_lock 或保证 msgs 为快照。
        """
        kept: list[dict] = []
        fold: list[dict] = []
        user_pos = [
            i for i, m in enumerate(msgs)
            if m.get("role") == "user" and m.get("msg_type") in (None, "normal")
        ]
        keep_start = 0
        
        if keep_recent <= 0:
            keep_recent = 1
        if len(user_pos) >= keep_recent:
            keep_start = user_pos[-keep_recent]
        for i, m in enumerate(msgs):
            is_user = m.get("role") == "user" and m.get("msg_type") in (None, "normal")
            if is_user or m.get("msg_type") == "summary" or i >= keep_start:
                kept.append(m)
            else:
                fold.append(m)
        return kept, fold

    @staticmethod
    def _is_doc_line(m: dict) -> bool:
        """文档类消息行判定（v3.19 §7.6）：大文档阅读产物（msg_type='reading'）与
        tool 结果行（文档原文类）——折叠时跳过摘要输入（原文归档 + 源文件可重演，
        不值得摘要损耗）。"""
        return m.get("msg_type") == "reading" or m.get("role") == "tool"

    def _fold_summary_input(self, fold: list[dict], kept: list[dict], msgs: list[dict],
                            cfg: dict | None = None) -> list[dict]:
        """统一构建压缩/折叠的摘要输入（v3.28 复盘：四个压缩函数共用，行为一致）。

        组成：
        1. fold 区（排除文档类行 §7.6）——被压缩的 assistant/tool 原文；
        2. 已有摘要作背景（kept 区 summary，P5 不重折叠但作背景并入新摘要）；
        3. **fold 时间范围内（首尾 id 之间）的 user 原话**——P1 使 user 消息全部留在
           kept，折叠区摘要输入原本不含任何用户原话，reset 风格「需求演变史」桶只能
           靠 LLM 从 assistant 内容推断，折叠内容少时幻觉"无用户需求记录"
           （2026-08 实测事故）。注入真实用户原话，LLM 有素材可写需求演变史
           （user 行不归档、仍在消息流，这里仅作为摘要素材）；
        4. 摘要成文时统一附带「以最后用户对话为准」提醒（见 _call_summarizer 的
           SUMMARY_DECISION_DISCLAIMER）——不再做词表判定注入（C21 的 revision_intent
           复用已随词表机制整体删除，2026-08-17）。

        return 组成如上；同时返回 old_summaries（调用方压缩后删除旧摘要用）。

        Returns:
            (summary_input, old_summaries)：摘要输入 list[dict]（为空时含占位行）
            + 待删除的旧摘要行列表（可能为空）。
        """
        summary_input = [m for m in fold if not self._is_doc_line(m)]
        old_summaries = [m for m in kept if m.get("msg_type") == "summary"]
        if old_summaries:
            old_text = "\n\n".join(
                f"【历史摘要】\n{m['content']}" for m in old_summaries if m.get("content")
            )
            if old_text:
                summary_input.insert(0, {"role": "system", "content": old_text, "reasoning_content": ""})
        if fold:
            
            
            
            fold_max = fold[-1]["id"]
            user_quotes = [
                m for m in msgs
                if (m.get("role") == "user" and m.get("msg_type") in (None, "normal")
                    and m["id"] <= fold_max)
            ][-10:]
            for m in user_quotes:
                content = (m.get("content") or "").strip()
                if content:
                    summary_input.append({"role": "user", "content": content, "reasoning_content": ""})
        if not summary_input:
            summary_input = [{"role": "system", "content": "（无可压缩文本内容）", "reasoning_content": ""}]
        return summary_input, old_summaries

    
    
    
    SUMMARY_DECISION_DISCLAIMER = "本摘要基于历史会话生成，一切决策的最终决定必须以最后与用户的对话为准。"

    
    
    
    
    
    SUMMARY_BUDGETS = {"block": 700, "merge": 1200, "normal": 1200, "reset": 1200}
    SUMMARY_TRUNCATE_MARK = "（摘要超限已截断）"

    def _finalize_summary_text(self, text: str, style: str | None = None) -> str:
        """统一在摘要成文时附加决策提醒（替代旧 C21 词表注入）。

        style 用于长度机械兜底（block/merge/normal/reset 预算不同，见
        SUMMARY_BUDGETS）：超预算截断并附加截断标记——LLM 不守 prompt
        字数要求时不再放任单段摘要失控（此前仅靠 2048 token 的 API 截断，
        余量过大形同虚设）。所有路径（LLM 成功/降级/启发式）统一覆盖。
        """
        if not text:
            return text
        budget = self.SUMMARY_BUDGETS.get(style or "normal", self.SUMMARY_BUDGETS["normal"])
        if _estimate_tokens(text) > budget:
            text = _truncate_to_budget(text, budget)
            text = f"{text}{self.SUMMARY_TRUNCATE_MARK}"
        return f"{text}\n\n【摘要说明】{self.SUMMARY_DECISION_DISCLAIMER}"

    async def _call_summarizer(self, msgs: list[dict], style: str | None = None) -> str:
        """统一摘要调用：优先 LLM summarizer（支持可选 style="reset"），异常回退启发式。

        兼容旧注入形态（单参闭包 / 测试用 FakeLLM 对象）：对象不可调用 → 启发式；
        可调用但不支持 style 参数 → 单参重试；其他异常 → 启发式。
        所有路径返回前统一附加 SUMMARY_DECISION_DISCLAIMER。
        """
        if not self.summarizer:
            return self._finalize_summary_text(self._heuristic_summary(msgs), style=style)
        try:
            if style:
                return self._finalize_summary_text(await self.summarizer(msgs, style=style), style=style)
            return self._finalize_summary_text(await self.summarizer(msgs), style=style)
        except TypeError:
            if not callable(self.summarizer):
                return self._finalize_summary_text(self._heuristic_summary(msgs), style=style)  
            try:
                return self._finalize_summary_text(await self.summarizer(msgs), style=style)  
            except Exception:
                return self._finalize_summary_text(self._heuristic_summary(msgs), style=style)
        except Exception:
            return self._finalize_summary_text(self._heuristic_summary(msgs), style=style)

    
    
    _HEURISTIC_DEGRADE_MARK = "（启发式摘要：LLM 摘要不可用，已降级）"

    def _heuristic_summary(self, msgs: list[dict]) -> str:
        """启发式回退 + 降级显式标注（E2 验收：摘要降级必须显式标注）。"""
        text = self._build_summary(msgs)
        if not text:
            return text
        return f"{self._HEURISTIC_DEGRADE_MARK}\n\n{text}"

    
    _KW_SPLIT_RE = re.compile(r"[^\w\u4e00-\u9fff]+")

    async def _call_pyramid_summarizer(self, msgs: list[dict], style: str) -> str:
        """块摘要（style="block"）/ 上层合并（style="merge"）的摘要 LLM 调用。

        LLM 优先（复用 make_llm_summarizer 注入链路，style 动态切专用 prompt）；
        失败降级（§3.3）：机械截断 ≤80 字 + TF 名词关键词，照常推进水位、不阻塞轮次；
        机械降级本身异常 → 上抛（调用方不归档该批，水位未推进，下次触发天然重试）。
        所有路径返回前统一附加 SUMMARY_DECISION_DISCLAIMER。
        """
        if not self.summarizer:
            return self._finalize_summary_text(self._heuristic_block_summary(msgs), style=style)
        try:
            return self._finalize_summary_text(await self.summarizer(msgs, style=style), style=style)
        except TypeError:
            if not callable(self.summarizer):
                return self._finalize_summary_text(self._heuristic_block_summary(msgs), style=style)  
            try:
                return self._finalize_summary_text(await self.summarizer(msgs), style=style)  
            except Exception:
                return self._finalize_summary_text(self._heuristic_block_summary(msgs), style=style)
        except Exception:
            return self._finalize_summary_text(self._heuristic_block_summary(msgs), style=style)

    def _tf_keywords(self, text: str, top: int = 6) -> list[str]:
        """TF 名词关键词（机械降级用，§3.3）：按非词字符切分取词频 Top-N。

        中文无分词器：长中文句（>12 字）视为句子丢弃；标识符/路径（_IDENT_RE）
        加权计入（编码协作场景路径/文件名是最有价值的检索词）。
        """
        freq: dict[str, int] = {}
        for tok in self._KW_SPLIT_RE.split((text or "").lower()):
            tok = tok.strip()
            if len(tok) < 2 or tok in self._STOP_WORDS or tok.isdigit():
                continue
            if any('\u4e00' <= c <= '\u9fff' for c in tok) and len(tok) > 12:
                continue  
            freq[tok] = freq.get(tok, 0) + 1
        for m in self._IDENT_RE.findall(text or ""):
            ident = m.strip("/\\.")
            if len(ident) >= 4:
                freq[ident] = freq.get(ident, 0) + 2
        return [t for t, _ in sorted(freq.items(), key=lambda x: -x[1])[:top]]

    def _heuristic_block_summary(self, msgs: list[dict]) -> str:
        """块摘要机械降级（§3.3）：原文截断 ≤80 字 + TF 名词关键词。

        与旧 _heuristic_summary（五维大摘要）区分；带降级标注（E2 口径）。
        纯本地实现，异常上抛——由调用方决定不归档该批（幂等重试）。
        """
        text = "\n".join(
            (m.get("content") or "").strip() for m in (msgs or [])
            if (m.get("content") or "").strip()
        )
        excerpt = text[:80].strip()
        if len(text) > 80:
            excerpt += "…"
        kws = self._tf_keywords(text, top=6)
        kw_text = "、".join(kws) if kws else "（无）"
        return (
            f"{self._HEURISTIC_DEGRADE_MARK}\n"
            f"（块摘要降级：{excerpt or '（无可压缩内容）'}）\n"
            f"关键词：{kw_text}"
        )

    async def reset_fold(self, conv_id: str) -> str | None:
        """深度重置折叠（v3.19 详细设计 06 §4.4，核心机制二）——模拟开新窗口。

        折叠区划分同 `_partition_fold`（P1 user 永不压 / P5 摘要不重折叠），但保留
        轮数 = `reset_fold_keep_recent`（默认 2，较常规压缩保留更少）；
        fold 区 → reset 风格摘要（需求演变史/当前状态事实/硬约束/待办/已归档说明，
        **无旧决策理由桶**，抗锚定）+ archived 归档；更新 last_compress_id 水位
        （常规压缩不立刻再触发）+ last_fold_msg_id（折叠间隔计数）。

        事件驱动（需求变更/手动按钮），不受压缩防抖与触发线限制。
        返回摘要文本；无可折叠内容返回 None。
        """
        async with self._compress_lock(conv_id):
            cfg = config_var.get() or {}
            ctx_cfg = cfg.get("context") or {}
            keep_recent = ctx_cfg.get("reset_fold_keep_recent", DEFAULT_RESET_FOLD_KEEP_RECENT)
            try:
                keep_recent = int(keep_recent)
            except (TypeError, ValueError):
                keep_recent = DEFAULT_RESET_FOLD_KEEP_RECENT
            if keep_recent < 0:
                keep_recent = DEFAULT_RESET_FOLD_KEEP_RECENT

            with self.conn_lock:
                rows = self.conn.execute(
                    "SELECT id, role, content, msg_type, COALESCE(reasoning_content, '') FROM messages "
                    "WHERE conversation_id = ? AND msg_type IN ('normal', 'summary', 'reading') ORDER BY id",
                    (conv_id,),
                ).fetchall()
            msgs = [
                {"id": r[0], "role": r[1], "content": r[2], "msg_type": r[3], "reasoning_content": r[4]}
                for r in rows
            ]
            kept, fold = self._partition_fold(msgs, keep_recent)
            if not fold:
                return None  

            summary_input, old_summaries = self._fold_summary_input(fold, kept, msgs, cfg)

            summary = await self._call_summarizer(summary_input, style="reset")

            with self.conn_lock:
                fold_ids = [m["id"] for m in fold]
                
                
                self._archive_messages(fold_ids)
                self.conn.execute(
                    "INSERT INTO messages (conversation_id, role, content, msg_type, source, speaker, created_at) "
                    "VALUES (?, 'system', ?, 'summary', 'direct', '', ?)",
                    (conv_id, summary, datetime.now(timezone.utc).isoformat()),
                )
                
                if old_summaries:
                    old_ids = [m["id"] for m in old_summaries]
                    old_ph = ",".join("?" for _ in old_ids)
                    self.conn.execute(f"DELETE FROM messages WHERE id IN ({old_ph})", old_ids)
                
                last_id = max(m["id"] for m in msgs)
                self.conn.execute(
                    "UPDATE conversations SET last_compress_id = ?, last_fold_msg_id = ? WHERE id = ?",
                    (last_id, last_id, conv_id),
                )
                
                self._build_and_store_index(conv_id, summary, fold, "reset", cfg)
                self.conn.commit()
            try:
                await self._run_compress_hooks(conv_id, fold)
            except Exception as e:  # noqa: BLE001
                logger.warning("fact 候选提取失败（不阻塞压缩）: %s", e)
            return summary

    def get_fold_interval(self, conv_id: str) -> tuple[int, int]:
        """深度折叠前置判定数据（v3.19 §4.3）：返回 (user_turns_total, user_turns_since_last_fold)。

        - user_turns_total：会话 user 提问总轮数（normal 消息）——≥2 才有可折叠内容；
        - user_turns_since_last_fold：距上次深度折叠（last_fold_msg_id 水位）的 user 轮数
          ——≥ reset_fold_turns 才允许再次触发（防连续触发）。
        """
        try:
            with self.conn_lock:
                row = self.conn.execute(
                    "SELECT last_fold_msg_id FROM conversations WHERE id = ?", (conv_id,)
                ).fetchone()
                last_fold_id = row[0] if row else 0
                total = self.conn.execute(
                    "SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND role = 'user' AND msg_type = 'normal'",
                    (conv_id,),
                ).fetchone()[0]
                since = self.conn.execute(
                    "SELECT COUNT(*) FROM messages WHERE conversation_id = ? AND role = 'user' AND msg_type = 'normal' AND id > ?",
                    (conv_id, last_fold_id),
                ).fetchone()[0]
            return int(total or 0), int(since or 0)
        except Exception:
            return 0, 0

    def get_compress_consecutive(self, conv_id: str) -> int:
        """读取压缩防抖计数（v3.19 §5.2，main.py 暂停提示用）。"""
        try:
            with self.conn_lock:
                row = self.conn.execute(
                    "SELECT compress_consecutive FROM conversations WHERE id = ?", (conv_id,)
                ).fetchone()
            return int(row[0] or 0) if row else 0
        except Exception:
            return 0

    

    def record_doc_file(self, conv_id: str, path: str, mtime: float, size: int, file_hash: str = "") -> None:
        """file_read 成功后记录文件元数据（哈希 + mtime，§7.4 失效检测用）。

        前置区注入前校验：文件被改（哈希/mtime 变化）→ 移除旧内容 + 标记 stale，
        模型下次提及时重新 file_read。last_mention_id 初始化为当前最新消息 id——
        "刚读过的文件天然 active"（读文件 = 使用中，后续轮次不再提及则按 quiescent 归档）。
        """
        try:
            with self.conn_lock:
                row = self.conn.execute(
                    "SELECT MAX(id) FROM messages WHERE conversation_id = ?", (conv_id,)
                ).fetchone()
                last_id = int(row[0] or 0) if row else 0
                self.conn.execute(
                    "INSERT OR REPLACE INTO doc_cache (conv_id, path, mtime, size, hash, last_mention_id, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (conv_id, path, mtime, size, file_hash, last_id,
                     datetime.now(timezone.utc).isoformat()),
                )
                self.conn.commit()
        except Exception:
            pass

    def get_doc_cache(self, conv_id: str) -> list[dict]:
        """读取该会话的文档缓存条目（最近更新优先）。"""
        try:
            with self.conn_lock:
                rows = self.conn.execute(
                    "SELECT path, mtime, size, hash, last_mention_id FROM doc_cache WHERE conv_id = ? ORDER BY updated_at DESC",
                    (conv_id,),
                ).fetchall()
            return [
                {"path": r[0], "mtime": r[1] or 0, "size": r[2] or 0, "hash": r[3] or "",
                 "last_mention_id": r[4] or 0}
                for r in rows
            ]
        except Exception:
            return []

    def remove_doc_cache(self, conv_id: str, path: str | None = None) -> None:
        """移除文档缓存条目（§7.1 inactive 归档 / §7.4 失效 stale）。

        path=None 时清空该会话全部条目（会话删除/手动重置）。
        """
        try:
            with self.conn_lock:
                if path is None:
                    self.conn.execute("DELETE FROM doc_cache WHERE conv_id = ?", (conv_id,))
                else:
                    self.conn.execute(
                        "DELETE FROM doc_cache WHERE conv_id = ? AND path = ?", (conv_id, path)
                    )
                self.conn.commit()
        except Exception:
            pass

    def get_messages_since(self, conv_id: str, after_id: int = 0) -> list[dict]:
        """读取 after_id 之后的消息（user/assistant 文本，含 thinking），供提及检测。

        机制五（§7.1）active 判定：最近 mention_window 轮消息（user/assistant 文本）
        中出现该文件路径 → 前置区注入。
        """
        try:
            with self.conn_lock:
                rows = self.conn.execute(
                    "SELECT id, role, content, COALESCE(reasoning_content, '') FROM messages "
                    "WHERE conversation_id = ? AND id > ? AND role IN ('user','assistant') "
                    "AND msg_type IN ('normal','summary','reading') ORDER BY id",
                    (conv_id, after_id),
                ).fetchall()
            return [
                {"id": r[0], "role": r[1], "content": (r[2] or "") + "\n" + (r[3] or "")}
                for r in rows
            ]
        except Exception:
            return []

    def get_recent_window_base(self, conv_id: str, rounds: int) -> int:
        """最近 rounds 轮的窗口起点消息 id（机制五 §7.1）：从最新往前数第 rounds 个
        user 消息（normal）的 id；不足 rounds 轮返回 0（窗口覆盖全部）。

        用于 active/inactive 判定：提及消息 id ≥ 窗口起点 → 窗口内（active）。
        """
        try:
            with self.conn_lock:
                rows = self.conn.execute(
                    "SELECT id FROM messages WHERE conversation_id = ? AND role = 'user' "
                    "AND msg_type = 'normal' ORDER BY id DESC LIMIT ?",
                    (conv_id, rounds),
                ).fetchall()
            if not rows:
                return 0
            return int(min(r[0] for r in rows))
        except Exception:
            return 0

    def update_doc_mention(self, conv_id: str, path: str, msg_id: int) -> None:
        """更新文档最近提及消息 id（机制五 §7.1，build_messages 提及检测时调用）。"""
        try:
            with self.conn_lock:
                self.conn.execute(
                    "UPDATE doc_cache SET last_mention_id = ? WHERE conv_id = ? AND path = ?",
                    (msg_id, conv_id, path),
                )
                self.conn.commit()
        except Exception:
            pass

    def _archive_messages(self, ids: list[int]) -> None:
        """v3.18（§12#56）：压缩归档——UPDATE msg_type='archived' 行内全留（content + reasoning_content）。

        archived 行只可检索（search_messages）、绝不注入上下文（get_recent_messages 过滤）。
        调用方须持有 conn_lock。
        """
        if not ids:
            return
        ph = ",".join("?" for _ in ids)
        self.conn.execute(f"UPDATE messages SET msg_type='archived' WHERE id IN ({ph})", ids)

    
    _INDEX_VERSION = 1
    
    _IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_./\\-]{2,}")
    
    _STOP_WORDS = frozenset({
        "the", "and", "for", "that", "this", "with", "you", "are", "not",
        "but", "have", "than", "then", "can", "all", "was", "will", "just",
        "about", "from", "they", "would", "could", "what", "which",
    })

    def _parse_fold_index(self, summary_text: str, fold: list[dict],
                          style: str, cfg: dict | None = None) -> dict | None:
        """从摘要 LLM 输出解析 Fold Index 段（§4.2）。

        从 summary_text 提取 ## Fold Index 段，取段内 JSON → json.loads → 校验结构
        → 补 msg_ids（按 sections 顺序把 fold 区消息 id 等分切块填入）。
        失败（无该段/JSON 非法/校验不过）返回 None（走 _heuristic_fold_index）。
        任何异常不上抛（不阻塞折叠）。
        """
        if not summary_text or not fold:
            return None
        _, max_tags, max_sections = _fold_index_cfg(cfg)
        try:
            
            marker = summary_text.find("## Fold Index")
            if marker == -1:
                marker = summary_text.find("Fold Index")
            if marker == -1:
                return None
            
            seg = summary_text[marker:]
            seg = re.sub(r"^##\s*Fold Index\s*", "", seg).strip()
            seg = re.sub(r"^```(?:json)?\s*", "", seg).strip()
            seg = re.sub(r"\s*```$", "", seg).strip()
            brace_start = seg.find("{")
            if brace_start == -1:
                return None
            
            brace_end = seg.rfind("}")
            if brace_end == -1 or brace_end <= brace_start:
                return None
            json_str = seg[brace_start:brace_end + 1]
            data = json.loads(json_str)
            tags = data.get("tags") or []
            sections = data.get("sections") or []
            if not isinstance(tags, list) or not isinstance(sections, list):
                return None
            if not tags or not sections:
                return None
            
            for s in sections:
                if not isinstance(s, dict):
                    return None
                if "id" not in s or "title" not in s or "keywords" not in s:
                    return None
                if not isinstance(s.get("keywords"), list):
                    return None
            
            fold_ids = [m["id"] for m in fold]
            n_sections = len(sections)
            chunked = self._chunk_ids(fold_ids, n_sections)
            for i, s in enumerate(sections):
                s["msg_ids"] = chunked[i] if i < len(chunked) else []
            
            tags = [str(t) for t in tags[:max_tags]]
            sections = sections[:max_sections]
            for s in sections:
                s["keywords"] = [str(k) for k in (s.get("keywords") or [])[:5]]
                s["title"] = str(s.get("title") or "")[:30]
                
                
                if style == "reset":
                    s["hint"] = ""
                else:
                    s["hint"] = str(s.get("hint") or "")[:60]
            return {
                "version": self._INDEX_VERSION,
                "style": style,
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "fallback": False,
                "tags": tags,
                "sections": sections,
            }
        except Exception:
            return None

    def _heuristic_fold_index(self, fold: list[dict], style: str,
                              cfg: dict | None = None) -> dict:
        """机械兜底生成索引（§4.3，0 LLM，fallback=true）。

        tags = fold 区消息内容抽取（路径/标识符正则 + 词频 Top-N，去停用词）；
        sections = 按 fold 消息 id 等分切块（不能按 user 轮边界——P1 使 user 全在 kept）。
        """
        _, max_tags, max_sections = _fold_index_cfg(cfg)
        
        word_freq: dict[str, int] = {}
        for m in fold:
            content = (m.get("content") or "") + "\n" + (m.get("reasoning_content") or "")
            for match in self._IDENT_RE.findall(content):
                w = match.lower()
                if w in self._STOP_WORDS or len(w) < 3:
                    continue
                word_freq[w] = word_freq.get(w, 0) + 1
        sorted_words = sorted(word_freq.items(), key=lambda x: -x[1])
        tags = [w for w, _ in sorted_words[:max_tags]]
        if not tags:
            tags = ["(folded)"]
        
        
        fold_ids = [m["id"] for m in fold]
        n_sections = min(max_sections, max(1, len(fold_ids)))
        if n_sections < 1:
            n_sections = 1
        chunked = self._chunk_ids(fold_ids, n_sections)
        sections = []
        for i, ids in enumerate(chunked):
            block_msgs = [m for m in fold if m["id"] in ids]
            title = ""
            if block_msgs:
                first_content = (block_msgs[0].get("content") or "").strip()
                title = first_content[:30] if first_content else f"分区 {i + 1}"
            
            kw_freq: dict[str, int] = {}
            for m in block_msgs:
                content = (m.get("content") or "")
                for match in self._IDENT_RE.findall(content):
                    w = match.lower()
                    if w in self._STOP_WORDS or len(w) < 3:
                        continue
                    kw_freq[w] = kw_freq.get(w, 0) + 1
            kws = [w for w, _ in sorted(kw_freq.items(), key=lambda x: -x[1])[:3]]
            sections.append({
                "id": i + 1,
                "title": title or f"分区 {i + 1}",
                "hint": "",
                "keywords": kws or ["(no-keywords)"],
                "msg_ids": ids,
            })
        return {
            "version": self._INDEX_VERSION,
            "style": style,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "fallback": True,
            "tags": tags,
            "sections": sections,
        }

    @staticmethod
    def _chunk_ids(ids: list[int], n: int) -> list[list[int]]:
        """把 ids 等分为 n 块（§4.2：余数补到末分区，空列表防御）。"""
        if n < 1:
            n = 1
        if not ids:
            return [[] for _ in range(n)]
        base = len(ids) // n
        rem = len(ids) % n
        result = []
        idx = 0
        for i in range(n):
            
            size = base + (1 if i >= n - rem else 0)
            if size == 0:
                result.append([])
            else:
                result.append(ids[idx:idx + size])
                idx += size
        return result

    def _scan_index_pollution(self, index_data: dict) -> None:
        """抗锚定机械校验（§4.4 单词级口径，in-place 修改 index_data）。

        对 tags / keywords / title / hint 逐位置扫描 VETO_MARKERS：
        - tags / keywords 列表级：命中旧方案词且列表内无标注词 → 删除该单个词；
        - title：命中旧方案词且无标注 → hint 置空（title 保留）；
        - hint：命中旧方案词且无标注 → hint 置空。
        标注词（"已变更"/"重新评估"/"旧方案"等）本身合规，判为保留。
        """
        from backend.memory.summarizer import VETO_MARKERS, _NEG_MARKERS

        def has_marker(words: list[str], markers) -> bool:
            return any(m in " ".join(words) for m in markers)

        
        tags = index_data.get("tags") or []
        if has_marker(tags, VETO_MARKERS) and not has_marker(tags, _NEG_MARKERS):
            index_data["tags"] = [
                t for t in tags
                if not any(m in t for m in VETO_MARKERS) or any(m in t for m in _NEG_MARKERS)
            ]
            if not index_data["tags"]:
                index_data["tags"] = ["(sanitized)"]
        
        for s in index_data.get("sections") or []:
            kws = s.get("keywords") or []
            if has_marker(kws, VETO_MARKERS) and not has_marker(kws, _NEG_MARKERS):
                s["keywords"] = [
                    k for k in kws
                    if not any(m in k for m in VETO_MARKERS) or any(m in k for m in _NEG_MARKERS)
                ]
                if not s["keywords"]:
                    s["keywords"] = ["(sanitized)"]
            title = s.get("title") or ""
            if any(m in title for m in VETO_MARKERS) and not any(m in title for m in _NEG_MARKERS):
                s["hint"] = ""
            hint = s.get("hint") or ""
            if any(m in hint for m in VETO_MARKERS) and not any(m in hint for m in _NEG_MARKERS):
                s["hint"] = ""

    def _store_index_row(self, conv_id: str, index_data: dict) -> int | None:
        """插入新 index 行 + 删除旧 index 行（§5.1，调用方须持有 conn_lock）。

        返回新 index 行 id（失败时 None；不抛异常）。
        """
        try:
            content = json.dumps(index_data, ensure_ascii=False)
            cursor = self.conn.execute(
                "INSERT INTO messages (conversation_id, role, content, msg_type, source, speaker, created_at) "
                "VALUES (?, 'system', ?, 'index', 'direct', '', ?)",
                (conv_id, content, datetime.now(timezone.utc).isoformat()),
            )
            new_id = cursor.lastrowid
            
            self.conn.execute(
                "DELETE FROM messages WHERE conversation_id = ? AND msg_type = 'index' AND id != ?",
                (conv_id, new_id),
            )
            return new_id
        except Exception:
            return None

    def _build_and_store_index(self, conv_id: str, summary_text: str, fold: list[dict],
                               style: str, cfg: dict | None = None) -> dict | None:
        """折叠落库后统一构建并存储索引（§4.1~§4.4 + §5.1）。

        顺序：LLM 解析（_parse_fold_index）→ 失败走机械兜底（_heuristic_fold_index）
        → 抗锚定校验（_scan_index_pollution）→ 落库（_store_index_row）。
        任何失败不阻塞折叠（返回 None）。
        """
        enabled, _, _ = _fold_index_cfg(cfg)
        if not enabled:
            return None
        if not fold:
            return None
        index_data = self._parse_fold_index(summary_text, fold, style, cfg)
        if index_data is None:
            index_data = self._heuristic_fold_index(fold, style, cfg)
        self._scan_index_pollution(index_data)
        self._store_index_row(conv_id, index_data)
        return index_data

    @_locked
    def list_fold_indexes(self, conv_id: str) -> list[dict]:
        """返回当前会话的折叠索引目录（§6.2，正常只有一条；fold_index=false 时返回空）。"""
        enabled, _, _ = _fold_index_cfg(config_var.get())
        if not enabled:
            return []
        try:
            rows = self.conn.execute(
                "SELECT id, content, created_at FROM messages "
                "WHERE conversation_id = ? AND msg_type = 'index' ORDER BY id DESC",
                (conv_id,),
            ).fetchall()
        except Exception:
            return []
        result = []
        for r in rows:
            try:
                data = json.loads(r[1])
                data["index_id"] = r[0]
                data["created_at"] = r[2]
                result.append(data)
            except Exception:
                continue
        return result

    def search_section(self, conv_id: str, section_id: int,
                       index_id: int | None = None, limit: int = 10) -> list[dict]:
        """按 section id 检索对应原文（§6.3）。

        index_id 未指定时取最新 index 行。返回 msg_ids 对应的消息（archived 原文
        或独立 summary 行，统一落库后无被覆盖的原文行）。
        """
        enabled, _, _ = _fold_index_cfg(config_var.get())
        if not enabled:
            return []
        try:
            with self.conn_lock:
                if index_id is None:
                    row = self.conn.execute(
                        "SELECT id, content FROM messages "
                        "WHERE conversation_id = ? AND msg_type = 'index' ORDER BY id DESC LIMIT 1",
                        (conv_id,),
                    ).fetchone()
                else:
                    row = self.conn.execute(
                        "SELECT id, content FROM messages WHERE id = ? AND msg_type = 'index'",
                        (index_id,),
                    ).fetchone()
            if not row:
                return []
            data = json.loads(row[1])
            sections = data.get("sections") or []
            target = None
            for s in sections:
                if s.get("id") == section_id:
                    target = s
                    break
            if not target:
                return []
            msg_ids = target.get("msg_ids") or []
            summary_msg_id = target.get("summary_msg_id")
            if not msg_ids and summary_msg_id is None:
                return []
            limit = max(1, min(int(limit), 50))
            with self.conn_lock:
                rows = []
                if msg_ids:
                    ph = ",".join("?" for _ in msg_ids)
                    rows = self.conn.execute(
                        f"SELECT id, role, content, msg_type, speaker, COALESCE(created_at, '') FROM messages "
                        f"WHERE id IN ({ph}) ORDER BY id",
                        msg_ids,
                    ).fetchall()
                out = [
                    {"id": r[0], "role": r[1], "content": r[2], "msg_type": r[3],
                     "speaker": r[4] or "", "created_at": r[5] or ""}
                    for r in rows
                ]
                
                
                
                if summary_msg_id is not None:
                    sr = self.conn.execute(
                        "SELECT id, role, content, msg_type, speaker, COALESCE(created_at, '') FROM messages WHERE id = ?",
                        (summary_msg_id,),
                    ).fetchone()
                    if sr:
                        out.append({
                            "id": sr[0], "role": sr[1], "content": sr[2], "msg_type": sr[3],
                            "speaker": sr[4] or "", "created_at": sr[5] or "",
                            "is_summary": True,
                        })
            return out[:limit]
        except Exception:
            return []

    

    def _build_summary(self, msgs: list[dict]) -> str:
        """启发式摘要（无 LLM 时的回退方案）。按四个维度尽力提取关键信息。"""
        goals = []
        replies = []
        for m in msgs:
            content = m["content"][:300]
            if m["role"] == "user":
                goals.append(content)
            elif m["role"] == "assistant" and content.strip():
                replies.append(content[:150])
        goal_text = "；".join(goals[-3:]) if goals else "（未记录）"
        reply_text = "；".join(replies[-2:]) if replies else "（未记录）"
        return (
            f"## 需求背景\n{goal_text}\n\n"
            f"## 核心诉求\n（参见需求背景）\n\n"
            f"## 实施计划\n{reply_text}\n\n"
            f"## 注意事项\n（未记录）"
        )

    def get_memory_details(self, conv_id: str) -> list[dict]:
        """已退役（v3.18 §12#56）：raw 备份目录删除，审计由 archived 行承担。

        保留方法签名兼容调用方，返回空列表（调用方应为零——此前全库零调用）。
        """
        return []

    @_locked
    def delete_conversation(self, conv_id: str):
        children = self.get_child_conversations(conv_id)
        for child in children:
            
            
            
            if child.get("skill") == "optimization":
                continue
            self.delete_conversation(child["id"])
        self.conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conv_id,))
        
        try:
            self.conn.execute("DELETE FROM pipeline_state WHERE conv_id = ?", (conv_id,))
        except Exception:
            pass
        
        
        
        try:
            self.conn.execute(
                "DELETE FROM conversation_trace WHERE conv_id = ?", (conv_id,)
            )
            self.conn.execute(
                "DELETE FROM conversation_trace WHERE parent_conv_id = ?", (conv_id,)
            )
            
            from backend.trace import drop_conv_buffers
            drop_conv_buffers(conv_id)
        except Exception:
            pass
        self._compress_locks.pop(conv_id, None)
        self._scene_switch_locks.pop(conv_id, None)
        
        if self.on_conversation_deleted is not None:
            try:
                self.on_conversation_deleted(conv_id)
            except Exception:
                pass
        self.conn.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))
        self.conn.commit()
        import shutil
        conv_mem_dir = os.path.join(self.memory_dir, conv_id)
        if os.path.isdir(conv_mem_dir):
            shutil.rmtree(conv_mem_dir, ignore_errors=True)
        _remove_conv_uploads(conv_id)

    @_locked
    def clear_conversation_context(self, conv_id: str):
        """清空会话上下文（会话本身保留）：删除全部消息 + 重置压缩水位 + 清理
        pipeline 运行状态与文档缓存，并删除 uploads/{conv_id} 目录。
        标题/场景/项目关系/记忆目录/流转 trace 保留。"""
        self.conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conv_id,))
        
        self.conn.execute(
            "UPDATE conversations SET compress_watermark = 0, pyramid_level0_count = 0, "
            "last_compress_id = 0, compress_consecutive = 0, last_fold_msg_id = 0 WHERE id = ?",
            (conv_id,),
        )
        try:
            self.conn.execute("DELETE FROM pipeline_state WHERE conv_id = ?", (conv_id,))
        except Exception:
            pass
        self.conn.commit()
        self.remove_doc_cache(conv_id)
        _remove_conv_uploads(conv_id)

    @_locked
    def update_title(self, conv_id: str, title: str):
        self.conn.execute(
            "UPDATE conversations SET title = ? WHERE id = ?",
            (title, conv_id),
        )
        self.conn.commit()

    @_locked
    def set_expertise(self, conv_id: str, expertise: list[str]):
        self.conn.execute(
            "UPDATE conversations SET expertise = ? WHERE id = ?",
            (json.dumps(expertise, ensure_ascii=False), conv_id),
        )
        self.conn.commit()

    @_locked
    def get_expertise(self, conv_id: str) -> list[str]:
        row = self.conn.execute(
            "SELECT expertise FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        if not row or not row[0]:
            return []
        try:
            return json.loads(row[0])
        except Exception:
            return []

    @_locked
    def set_skill(self, conv_id: str, skill: str):
        self.conn.execute(
            "UPDATE conversations SET skill = ? WHERE id = ?",
            (skill or "", conv_id),
        )
        self.conn.commit()

    @_locked
    def get_skill(self, conv_id: str) -> str:
        row = self.conn.execute(
            "SELECT skill FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        if not row:
            return ""
        return (row[0] or "").strip()

    
    
    
    
    

    async def switch_scene(self, conv_id: str, scene: str) -> dict:
        """场景切换（仅切换绑定，不折叠上下文）。

        场景名约定：本方法写入中文场景名（如「软件开发」）；存量旧名会话
        读取侧 _normalize_scene 归一。

        语义：
        - 幂等：目标场景 == 当前绑定场景 → 不切换（switched=False）
        - 用户显式切换（前端 ScenePicker / PUT /api/conversations/{id}/expertise）：
          不限次；不折叠上下文——上下文清理由「折叠上下文」按钮与自动压缩各自负责
        - folded/summary 字段保留（恒 False/None）供调用方兼容消费

        Returns:
            {"switched": bool, "folded": bool, "scene": str, "skill": str,
             "summary": str | None, "reason": str | None}
        """

        lock = self._scene_switch_locks.get(conv_id)
        if lock is None:
            lock = asyncio.Lock()
            self._scene_switch_locks[conv_id] = lock
        async with lock:
            return await self._switch_scene_locked(conv_id, scene)

    async def _switch_scene_locked(self, conv_id: str, scene: str) -> dict:
        """switch_scene 锁内实现（per-conv 锁已持有）。"""
        scene = (scene or "").strip()
        current = self.get_expertise(conv_id) or []
        cur_scene = current[0] if current else ""
        if not scene:
            return {"switched": False, "folded": False, "scene": "", "skill": "", "summary": None, "reason": "invalid_scene"}
        if scene == cur_scene:
            return {"switched": False, "folded": False, "scene": scene, "skill": self.get_skill(conv_id), "summary": None, "reason": "same_scene"}

        self.set_expertise(conv_id, [scene])
        return {
            "switched": True,
            "folded": False,
            "scene": scene,
            "skill": "",
            "summary": None,
            "reason": "manual",
        }

    
    
    
    

    @_locked
    def get_reading_notes(self, conv_id: str) -> list[dict]:
        row = self.conn.execute(
            "SELECT reading_notes FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        if not row or not row[0]:
            return []
        try:
            data = json.loads(row[0])
            return data if isinstance(data, list) else []
        except Exception:
            return []

    @_locked
    def set_reading_notes(self, conv_id: str, notes: list[dict]):
        self.conn.execute(
            "UPDATE conversations SET reading_notes = ? WHERE id = ?",
            (json.dumps(list(notes or []), ensure_ascii=False), conv_id),
        )
        self.conn.commit()

    @_locked
    def append_reading_notes(self, conv_id: str, file: str, strategy: str, note: str, batches: int = 1):
        """追加/合并一条阅读笔记（按 file 合并：同文件批次产物合并追加，批次计数累加）。"""
        notes = self.get_reading_notes(conv_id)
        now = datetime.now(timezone.utc).isoformat()
        for item in notes:
            if isinstance(item, dict) and item.get("file") == file:
                old = item.get("notes") or ""
                item["notes"] = (old + "\n\n" + (note or "")).strip()
                item["strategy"] = strategy or item.get("strategy") or ""
                item["batches"] = int(item.get("batches") or 0) + int(batches or 1)
                item["updated_at"] = now
                self.set_reading_notes(conv_id, notes)
                return
        notes.append({
            "file": file,
            "strategy": strategy or "",
            "batches": int(batches or 1),
            "notes": (note or "").strip(),
            "updated_at": now,
        })
        self.set_reading_notes(conv_id, notes)


    @_locked
    def get_max_msg_id(self, conv_id: str) -> int:
        row = self.conn.execute(
            "SELECT MAX(id) FROM messages WHERE conversation_id = ?", (conv_id,)
        ).fetchone()
        return row[0] if row and row[0] is not None else 0

    @_locked
    def is_subtask_conversation(self, conv_id: str) -> bool:
        row = self.conn.execute(
            "SELECT parent_id FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        return bool(row and row[0])

    

    @_locked
    def get_role_overrides(self, conv_id: str) -> dict:
        """返回会话的角色覆盖配置。结构同 config roles 子集，如：
        {"planner": {"provider_id": "glm", "model": "glm-5.2"}}
        无覆盖时返回空 dict。
        """
        row = self.conn.execute(
            "SELECT role_overrides FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        if not row or not row[0]:
            return {}
        try:
            return json.loads(row[0])
        except Exception:
            return {}

    @_locked
    def set_role_overrides(self, conv_id: str, overrides: dict):
        """整体覆盖会话的角色覆盖配置。传入空 dict 等于清除覆盖。"""
        self.conn.execute(
            "UPDATE conversations SET role_overrides = ? WHERE id = ?",
            (json.dumps(overrides, ensure_ascii=False), conv_id),
        )
        self.conn.commit()

    @_locked
    def get_permission_mode(self, conv_id: str) -> str:
        """返回会话级权限模式（plan/ask/auto/yolo），无覆盖返回空串。"""
        row = self.conn.execute(
            "SELECT permission_mode FROM conversations WHERE id = ?", (conv_id,)
        ).fetchone()
        return (row[0] or "").strip() if row else ""

    @_locked
    def set_permission_mode(self, conv_id: str, mode: str):
        """保存会话级权限模式，空串等于清除覆盖（回落全局默认）。"""
        self.conn.execute(
            "UPDATE conversations SET permission_mode = ? WHERE id = ?",
            ((mode or "").strip(), conv_id),
        )
        self.conn.commit()

    @_locked
    def upsert_memory_item(self, project_id, kind, subject, content, scope='project',
                           source_type='assistant', source_id='', confidence=0.5,
                           importance=0.5, metadata=None) -> str:
        """按 (project_id, content_hash) 幂等写入记忆项；同 subject 冲突时旧项置为 superseded。"""
        content_hash = hashlib.sha256(content.encode('utf-8')).hexdigest()[:16]
        row = self.conn.execute(
            "SELECT id FROM memory_items WHERE (project_id=? OR (project_id IS NULL AND ? IS NULL)) "
            "AND content_hash=? AND status='active' LIMIT 1",
            (project_id, project_id, content_hash),
        ).fetchone()
        if row:
            self.conn.execute(
                "UPDATE memory_items SET updated_at=? WHERE id=?",
                (int(time.time()), row[0]),
            )
            self.conn.commit()
            return row[0]
        now = int(time.time())
        self.conn.execute(
            "UPDATE memory_items SET status='superseded', updated_at=? WHERE "
            "(project_id=? OR (project_id IS NULL AND ? IS NULL)) AND subject=? AND status='active'",
            (now, project_id, project_id, subject),
        )
        new_id = uuid.uuid4().hex
        self.conn.execute(
            "INSERT INTO memory_items (id, project_id, conversation_id, kind, subject, content, content_hash, "
            "scope, source_type, source_id, confidence, importance, status, valid_from, valid_until, created_at, "
            "updated_at, last_accessed_at, access_count, metadata) "
            "VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, NULL, ?, ?, NULL, 0, ?)",
            (new_id, project_id, kind, subject, content, content_hash, scope, source_type, source_id,
             confidence, importance, now, now, now, json.dumps(metadata or {}, ensure_ascii=False)),
        )
        self.conn.commit()
        return new_id

    @_locked
    def get_active_memory_items(self, project_id, kind=None, limit=8) -> list[dict]:
        """返回项目下 active 且未过期（valid_until 为空或未到）的记忆项，按 importance/updated_at 降序。
        每次读取会刷新 last_accessed_at 并累计 access_count（更新异常静默忽略）。
        """
        sql = ("SELECT id, kind, subject, content, confidence, importance, source_type, source_id, "
               "created_at, updated_at FROM memory_items WHERE project_id=? AND status='active' "
               "AND (valid_until IS NULL OR valid_until > ?)")
        params = [project_id, int(time.time())]
        if kind:
            sql += " AND kind=?"
            params.append(kind)
        sql += " ORDER BY importance DESC, updated_at DESC LIMIT ?"
        params.append(limit)
        rows = self.conn.execute(sql, params).fetchall()
        items = [dict(r) for r in rows]
        now = int(time.time())
        for item in items:
            try:
                self.conn.execute(
                    "UPDATE memory_items SET last_accessed_at=?, access_count=access_count+1 WHERE id=?",
                    (now, item["id"]),
                )
            except Exception:
                pass
        self.conn.commit()
        return items

    @_locked
    def retract_memory_item(self, item_id) -> bool:
        """将记忆项状态置为 retracted（撤回），返回是否命中记录。"""
        cur = self.conn.execute(
            "UPDATE memory_items SET status='retracted', updated_at=? WHERE id=?",
            (int(time.time()), item_id),
        )
        self.conn.commit()
        return cur.rowcount > 0

    @_locked
    def insert_pending_memory(self, project_id, kind, subject, content, scope='project',
                              source_type='llm_extract', source_id='', confidence=0.6,
                              importance=0.4, metadata=None, conversation_id=None) -> str | None:
        """插入待确认候选记忆项（status='pending'，不注入上下文）。

        幂等去重：content_hash 已存在于 active/pending（同作用域）→ 返回 None（跳过）。
        用户确认（confirm_pending_memory）后才转为 active 参与注入。
        """
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
        dup = self.conn.execute(
            "SELECT id FROM memory_items WHERE "
            "(project_id=? OR (project_id IS NULL AND ? IS NULL)) AND content_hash=? "
            "AND status IN ('active','pending') LIMIT 1",
            (project_id, project_id, content_hash),
        ).fetchone()
        if dup:
            return None
        new_id = uuid.uuid4().hex
        now = int(time.time())
        self.conn.execute(
            "INSERT INTO memory_items (id, project_id, conversation_id, kind, subject, content, content_hash, "
            "scope, source_type, source_id, confidence, importance, status, valid_from, valid_until, created_at, "
            "updated_at, last_accessed_at, access_count, metadata) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, NULL, ?, ?, NULL, 0, ?)",
            (new_id, project_id, conversation_id, kind, subject, content, content_hash, scope,
             source_type, source_id, confidence, importance, now, now, now,
             json.dumps(metadata or {}, ensure_ascii=False)),
        )
        self.conn.commit()
        return new_id

    @_locked
    def confirm_pending_memory(self, item_id, scope='project', project_id=None) -> str | None:
        """待确认候选 → active（确认入库）。返回新激活项 id；候选不存在/非 pending 返回 None。

        - scope='global' → project_id 强制置 NULL（全局事实跨项目共享）；
        - 已有 active 同 content_hash（同作用域）→ 该候选置 rejected（避免重复），返回既有 id；
        - 同 subject 旧 active → 置 superseded（沿用 upsert 语义）。
        """
        row = self.conn.execute("SELECT * FROM memory_items WHERE id=?", (item_id,)).fetchone()
        if not row or row["status"] != "pending":
            return None
        row = dict(row)
        if scope not in ("project", "global"):
            scope = row.get("scope") or "project"
        if scope == "global":
            project_id = None
        now = int(time.time())
        dup = self.conn.execute(
            "SELECT id FROM memory_items WHERE "
            "(project_id=? OR (project_id IS NULL AND ? IS NULL)) AND content_hash=? "
            "AND status='active' AND id != ? LIMIT 1",
            (project_id, project_id, row["content_hash"], item_id),
        ).fetchone()
        if dup:
            self.conn.execute(
                "UPDATE memory_items SET status='rejected', updated_at=? WHERE id=?",
                (now, item_id),
            )
            self.conn.commit()
            return dup[0]
        self.conn.execute(
            "UPDATE memory_items SET status='superseded', updated_at=? WHERE "
            "(project_id=? OR (project_id IS NULL AND ? IS NULL)) AND subject=? "
            "AND status='active' AND id != ?",
            (now, project_id, project_id, row["subject"], item_id),
        )
        self.conn.execute(
            "UPDATE memory_items SET status='active', scope=?, project_id=?, source_type='user_confirm', "
            "confidence=?, updated_at=? WHERE id=?",
            (scope, project_id, max(float(row.get("confidence") or 0.5), 0.8), now, item_id),
        )
        self.conn.commit()
        return item_id

    @_locked
    def reject_pending_memory(self, item_id) -> bool:
        """拒绝待确认候选：置 rejected（审计保留），不参与任何列表/注入。"""
        cur = self.conn.execute(
            "UPDATE memory_items SET status='rejected', updated_at=? WHERE id=? AND status='pending'",
            (int(time.time()), item_id),
        )
        self.conn.commit()
        return cur.rowcount > 0

    @_locked
    def reject_all_pending_memory(self, project_id=None) -> int:
        """批量拒绝待确认候选：project_id 非空时只清该项目+全局候选，否则全量；返回清空数量。"""
        if project_id:
            cur = self.conn.execute(
                "UPDATE memory_items SET status='rejected', updated_at=? "
                "WHERE status='pending' AND (project_id=? OR project_id IS NULL)",
                (int(time.time()), project_id),
            )
        else:
            cur = self.conn.execute(
                "UPDATE memory_items SET status='rejected', updated_at=? WHERE status='pending'",
                (int(time.time()),),
            )
        self.conn.commit()
        return cur.rowcount

    @_locked
    def update_memory_item(self, item_id, subject=None, content=None, scope=None,
                           kind=None, project_id=None) -> bool:
        """编辑已确认记忆项（subject/content/scope/kind 可选字段；scope 改 global 时清 project_id）。"""
        row = self.conn.execute("SELECT id FROM memory_items WHERE id=?", (item_id,)).fetchone()
        if not row:
            return False
        sets: list[str] = []
        params: list = []
        if subject is not None:
            sets.append("subject=?")
            params.append(str(subject).strip()[:120] or "未命名")
        if content is not None and str(content).strip():
            c = str(content).strip()[:2000]
            sets.append("content=?")
            params.append(c)
            sets.append("content_hash=?")
            params.append(hashlib.sha256(c.encode("utf-8")).hexdigest()[:16])
        if scope is not None and scope in ("project", "global"):
            sets.append("scope=?")
            params.append(scope)
            if scope == "global":
                sets.append("project_id=NULL")
            elif project_id is not None:
                sets.append("project_id=?")
                params.append(project_id)
        if kind is not None:
            sets.append("kind=?")
            params.append(str(kind).strip()[:40] or "fact")
        if not sets:
            return False
        sets.append("updated_at=?")
        params.append(int(time.time()))
        params.append(item_id)
        self.conn.execute(
            f"UPDATE memory_items SET {', '.join(sets)} WHERE id=?", params
        )
        self.conn.commit()
        return True

    @_locked
    def get_active_global_memory_items(self, limit=8) -> list[dict]:
        """返回全局（scope='global'）active 且未过期的记忆项（跨项目共享），按 importance/updated_at 降序。"""
        rows = self.conn.execute(
            "SELECT id, kind, subject, content, confidence, importance, source_type, source_id, "
            "created_at, updated_at FROM memory_items WHERE scope='global' AND status='active' "
            "AND (valid_until IS NULL OR valid_until > ?) ORDER BY importance DESC, updated_at DESC LIMIT ?",
            (int(time.time()), limit),
        ).fetchall()
        items = [dict(r) for r in rows]
        now = int(time.time())
        for item in items:
            try:
                self.conn.execute(
                    "UPDATE memory_items SET last_accessed_at=?, access_count=access_count+1 WHERE id=?",
                    (now, item["id"]),
                )
            except Exception:
                pass
        self.conn.commit()
        return items

    @_locked
    def list_memory_items(self, project_id=None, status=None, limit=50, scope=None) -> list[dict]:
        """按条件列出记忆项（project_id/status/scope 可选；status 支持单值或列表），按 updated_at 降序。

        返回含 scope/status/project_id/project_name（LEFT JOIN projects）等展示字段。
        """
        sql = ("SELECT m.id, m.kind, m.subject, m.content, m.confidence, m.importance, m.source_type, "
               "m.source_id, m.scope, m.status, m.project_id, m.conversation_id, m.created_at, "
               "m.updated_at, p.name AS project_name "
               "FROM memory_items m LEFT JOIN projects p ON p.id = m.project_id WHERE 1=1")
        params = []
        if project_id:
            sql += " AND m.project_id=?"
            params.append(project_id)
        if status:
            if isinstance(status, (list, tuple)):
                ph = ",".join("?" for _ in status)
                sql += f" AND m.status IN ({ph})"
                params.extend(status)
            else:
                sql += " AND m.status=?"
                params.append(status)
        if scope:
            if isinstance(scope, (list, tuple)):
                ph = ",".join("?" for _ in scope)
                sql += f" AND m.scope IN ({ph})"
                params.extend(scope)
            else:
                sql += " AND m.scope=?"
                params.append(scope)
        sql += " ORDER BY m.updated_at DESC LIMIT ?"
        params.append(limit)
        rows = self.conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def extract_candidate_facts(self, messages) -> list:
        """由 LLM 提取器异步生成候选事实（memory-system-design §5.3）；当前为接口占位，返回空列表；
        可通过注入 self.fact_extractor 回调扩展。"""
        if callable(getattr(self, "fact_extractor", None)):
            try:
                return self.fact_extractor(messages)
            except Exception:
                return []
        return []

    async def _run_compress_hooks(self, conv_id: str, msgs: list[dict]) -> None:
        """压缩后置钩子：事实候选提取，失败只记日志、不阻塞压缩。"""
        try:
            await self._extract_fact_candidates(conv_id, msgs)
        except Exception as e:  # noqa: BLE001
            logger.warning("fact 候选提取失败（不阻塞压缩）: %s", e)

    async def _extract_fact_candidates(self, conv_id: str, msgs: list[dict]) -> list[dict]:
        """从刚压缩的折叠消息中提取候选事实（异步、best-effort，不阻塞压缩主流程）。

        - 受 config context.facts_extract 开关控制（默认开）；无 fact_extractor 注入 → 返回 []；
        - 只取 user 正文（content）：assistant 结论不作为事实来源，总预算 ~24k 字符，防输入膨胀；
          折叠区（P1 永不压 user）不含 user 原话时，按折叠区间从 messages 补取 user 行；
        - 候选经 insert_pending_memory 落库（status='pending'，同内容自动去重）；
          kind=decision/todo（需求与待办类）直接丢弃，只收稳定事实与长期规则；
          scope 一律 project（LLM 提取默认归属当前项目，全局由用户确认时切换）；
        - 追加到 self._last_fact_candidates（主循环经 take_last_fact_candidates 推送 WS）。
        """
        enabled = True
        try:
            ctx_cfg = (config_var.get() or {}).get("context") or {}
            enabled = ctx_cfg.get("facts_extract", True) is not False
        except Exception:
            enabled = True
        if not enabled:
            return []
        if not callable(getattr(self, "fact_extractor", None)):
            return []
        try:
            max_candidates = int((config_var.get() or {}).get("context", {}).get("facts_max_candidates", 5))
        except Exception:
            max_candidates = 5
        proj = self.get_project_by_conversation(conv_id) or {}
        project_id = proj.get("id") if isinstance(proj, dict) else None
        project_name = proj.get("name") if isinstance(proj, dict) else None
        input_msgs: list[dict] = []
        used = 0
        budget_chars = 24000
        fold_ids = [m.get("id") for m in (msgs or []) if isinstance(m.get("id"), int)]
        user_rows = [
            m for m in (msgs or [])
            if m.get("role") == "user" and (m.get("content") or "").strip()
        ]
        if fold_ids:
            with self.conn_lock:
                rows = self.conn.execute(
                    "SELECT id, content FROM messages WHERE conversation_id = ? AND role = 'user' "
                    "AND (msg_type IS NULL OR msg_type IN ('normal', 'archived')) "
                    "AND id BETWEEN ? AND ? ORDER BY id",
                    (conv_id, min(fold_ids), max(fold_ids)),
                ).fetchall()
            user_rows = [{"id": r[0], "content": r[1]} for r in rows] + user_rows
        seen = set()
        for m in sorted(user_rows, key=lambda x: x.get("id") or 0):
            key = m.get("id")
            if key is not None and key in seen:
                continue
            if key is not None:
                seen.add(key)
            content = (m.get("content") or "").strip()
            if not content:
                continue
            if used + len(content) > budget_chars:
                content = content[: max(0, budget_chars - used)]
                if not content:
                    break
            input_msgs.append({"role": "user", "content": content})
            used += len(content)
            if used >= budget_chars:
                break
        if not input_msgs:
            return []
        try:
            cands = await self.fact_extractor(input_msgs)
        except Exception as e:  # noqa: BLE001
            logger.info("fact_extractor 调用失败（跳过本轮提取）: %s", e)
            return []
        if not isinstance(cands, list):
            return []
        out: list[dict] = []
        for c in cands[:max_candidates]:
            if not isinstance(c, dict):
                continue
            content = str(c.get("content") or "").strip()[:2000]
            if not content:
                continue
            subject = str(c.get("subject") or "").strip()[:120] or content[:40]
            kind = str(c.get("kind") or "fact").strip()[:40]
            if kind in ("decision", "todo"):
                continue
            if kind not in FACT_KINDS:
                kind = "fact"
            scope = "project"  # v3.x：LLM 提取默认项目归属；全局由用户确认时切换
            try:
                importance = float(c.get("importance") or 0.5)
                importance = min(1.0, max(0.0, importance))
            except (TypeError, ValueError):
                importance = 0.5
            pid = project_id
            new_id = self.insert_pending_memory(
                project_id=pid, kind=kind, subject=subject, content=content, scope=scope,
                source_type="llm_extract", source_id=conv_id, confidence=0.6,
                importance=importance, conversation_id=conv_id,
                metadata={"project_name": project_name or ""},
            )
            if new_id:
                out.append({
                    "id": new_id, "kind": kind, "subject": subject, "content": content,
                    "scope": scope, "project_id": pid, "conversation_id": conv_id,
                    "project_name": project_name,
                    "status": "pending", "confidence": 0.6, "importance": importance,
                })
        self._last_fact_candidates.extend(out)
        if out:
            logger.info("fact candidates: conv=%s 提取 %d 条待确认候选", conv_id, len(out))
        return out

    def take_last_fact_candidates(self) -> list[dict]:
        """取出并清空本轮压缩产生的候选事实（供 main.py 推送 WS fact_candidates 事件）。"""
        items = self._last_fact_candidates or []
        self._last_fact_candidates = []
        return items

    @_locked
    def search_memory_items(self, keyword, project_id=None, limit=8) -> list[dict]:
        """LIKE 检索记忆项（%keyword% 匹配 content 与 subject），project_id 可选；status 不限
        （返回全部含 superseded/retracted 以便审计），按 updated_at 降序。"""
        sql = ("SELECT id, kind, subject, content, confidence, importance, source_type, source_id, "
               "status, created_at, updated_at FROM memory_items "
               "WHERE (content LIKE ? OR subject LIKE ?)")
        params = [f"%{keyword}%", f"%{keyword}%"]
        if project_id:
            sql += " AND project_id=?"
            params.append(project_id)
        sql += " ORDER BY updated_at DESC LIMIT ?"
        params.append(limit)
        rows = self.conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
