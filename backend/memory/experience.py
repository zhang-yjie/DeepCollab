"""经验包读写（data/experience）：路径入口、条目扫描、索引派生、写权限判定。

布局：
    <data>/experience/INDEX.md         派生索引（由条目头部重建，禁止手改）
    <data>/experience/**/*.md          经验条目（/exp 技能由模型写入）
    <data>/experience_backup/<时间戳>/  改写条目前的备份

条目头部（前 30 行内）两行：
    summary: 一句话说明这份文件记录什么
    when: 什么情况下该查这份文件
索引只输出这两行，所以索引永远与文件内容一致、可随时重建。

写权限：experience / experience_backup 子树仅在当前会话有活跃的经验总结技能
实例时直通，其余情况走常规授权（config.json、chat.db 等仍需用户授权）。
"""

import logging
import os
import re
import threading

from backend.config import get_data_dir

logger = logging.getLogger(__name__)

EXPERIENCE_DIRNAME = "experience"
PENDING_DIRNAME = "_pending"
INDEX_FILENAME = "INDEX.md"
BACKUP_DIRNAME = "experience_backup"
EXPERIENCE_SKILL_ID = "experience-summary"
HEADER_READ_BYTES = 2048
HEADER_SCAN_LINES = 30

_HEADER_RE = re.compile(r"^\s*(?:[-*]\s*)?(summary|when)\s*[:：]\s*(.+?)\s*$", re.I)
_write_lock = threading.RLock()


def get_experience_dir() -> str:
    return os.path.join(get_data_dir(), EXPERIENCE_DIRNAME)


def get_index_path() -> str:
    return os.path.join(get_experience_dir(), INDEX_FILENAME)


def get_experience_backup_dir() -> str:
    return os.path.join(get_data_dir(), BACKUP_DIRNAME)


def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def is_experience_path(full_path: str) -> bool:
    """路径是否落在经验包（含备份目录）子树内（realpath + normcase 比对，防 .. 与符号链接穿越）。"""
    if not full_path:
        return False
    target = _norm(full_path)
    for root in (get_experience_dir(), get_experience_backup_dir()):
        root_norm = _norm(root)
        try:
            if os.path.commonpath([target, root_norm]) == root_norm:
                return True
        except ValueError:
            continue
    return False


def is_experience_skill_active() -> bool:
    """当前会话是否有活跃的经验总结技能实例（写权限判定；异常一律按未激活）。"""
    try:
        from backend.core.context import fsm_state_var
        from backend.skill_engine.service import get_skill_service

        state = fsm_state_var.get()
        conv_id = str(getattr(state, "conv_id", "") or "")
        if not conv_id:
            return False
        inst = get_skill_service().runtime.arbiter.active_instance(conv_id)
        return bool(inst is not None and inst.skill_id == EXPERIENCE_SKILL_ID)
    except Exception:
        return False


def ensure_experience_dir() -> str:
    root = get_experience_dir()
    os.makedirs(root, exist_ok=True)
    return root


def parse_header(text: str) -> tuple[str, str]:
    """解析条目头部 summary/when（只扫前 30 行，取首个命中）。"""
    summary = ""
    when = ""
    for line in (text or "").splitlines()[:HEADER_SCAN_LINES]:
        m = _HEADER_RE.match(line)
        if not m:
            continue
        key = m.group(1).lower()
        val = m.group(2).strip()
        if key == "summary" and not summary:
            summary = val
        elif key == "when" and not when:
            when = val
        if summary and when:
            break
    return summary, when


def _read_head(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read(HEADER_READ_BYTES)
    except OSError:
        return ""


def scan_entries() -> list[dict]:
    """遍历经验条目（.md，排除 INDEX.md 与历史遗留的 _pending 目录）。"""
    root = get_experience_dir()
    if not os.path.isdir(root):
        return []
    out: list[dict] = []
    for cur, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != PENDING_DIRNAME]
        for name in files:
            if not name.lower().endswith(".md") or name == INDEX_FILENAME:
                continue
            full = os.path.join(cur, name)
            rel = os.path.relpath(full, root).replace("\\", "/")
            summary, when = parse_header(_read_head(full))
            out.append({
                "path": full,
                "rel": rel,
                "name": name,
                "summary": summary,
                "when": when,
            })
    out.sort(key=lambda e: e["rel"])
    return out


def build_index() -> str:
    """由条目文件头生成索引文本（派生数据，可随时重建）；无条目返回空串（不注入）。

    索引即 INDEX.md 全文，注入时整段发给模型：不设条数上限也不截断——
    文件按类别组织（一个文件一类），条目数天然有限；硬截断会切掉整行且无人察觉。
    """
    entries = scan_entries()
    if not entries:
        return ""
    lines = ["# 经验包索引（派生文件，由条目文件头自动生成，请勿手改）"]
    for e in entries:
        label = e["summary"] or "（未标注 summary）"
        when = f"｜适用：{e['when']}" if e["when"] else ""
        lines.append(f"- {label}{when}｜{e['rel']}")
    return "\n".join(lines)


def refresh_index() -> str:
    """重建索引并写回 INDEX.md（内容未变则不写盘）。"""
    text = build_index()
    with _write_lock:
        try:
            path = get_index_path()
            if not text:
                if os.path.isfile(path):
                    os.remove(path)
                return text
            ensure_experience_dir()
            old = ""
            if os.path.isfile(path):
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    old = f.read()
            if old != text:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
        except OSError as e:
            logger.warning("经验包索引写入失败: %s", e)
    return text


def load_index() -> str:
    """注入用读取入口：每次由文件重建（turn 级缓存由调用方负责），异常返回空串。"""
    try:
        return refresh_index()
    except Exception as e:  # noqa: BLE001
        logger.warning("经验包索引生成失败: %s", e)
        return ""
