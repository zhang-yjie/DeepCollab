"""迭代 20（详细设计 11 §3.4）：问题清单读写 + 状态流转。

存储：<data_dir>/evolution_issues.json（随 SUPERGUY_DATA_DIR 迁移，与 local_token 同目录）。
条目字段：id / conv_id / ts / scene / severity / problem / evidence / suggestion / status。
status 流转：open（待讨论）→ discussing（优化会话创建时）→ resolved（已解决）/ dismissed（用户否决）。
写盘：临时文件 + os.replace 原子写（对齐 10 号门禁的原子性要求）。
"""
import json
import logging
import os
import time
import uuid

logger = logging.getLogger(__name__)

_ISSUES_FILENAME = "evolution_issues.json"


def _issues_path(data_dir: str | None = None) -> str:
    if not data_dir:
        from backend.config import get_data_dir

        data_dir = get_data_dir()
    return os.path.join(data_dir, _ISSUES_FILENAME)


def load_issues(data_dir: str | None = None) -> list[dict]:
    """读取全部问题条目（文件缺失/损坏 → 空列表，不抛错）。"""
    p = _issues_path(data_dir)
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            items = data.get("issues")
            return list(items) if isinstance(items, list) else []
        if isinstance(data, list):
            return [i for i in data if isinstance(i, dict)]
    except (FileNotFoundError, json.JSONDecodeError, OSError) as e:
        logger.warning("evolution issues 读取失败（按空处理）: %s", e)
    return []


def _atomic_write_json(p: str, obj) -> None:
    d = os.path.dirname(p)
    os.makedirs(d, exist_ok=True)
    tmp = f"{p}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def save_issues(issues: list[dict], data_dir: str | None = None) -> None:
    _atomic_write_json(_issues_path(data_dir), {"issues": issues})


def append_issues(conv_id: str, entries: list[dict], scene: str = "", data_dir: str | None = None) -> int:
    """追加问题条目（同 conv_id + 同 problem 去重）。返回新增条数。"""
    issues = load_issues(data_dir)
    existing = {(i.get("conv_id"), i.get("problem")) for i in issues}
    now = time.time()
    added = 0
    for e in entries:
        problem = str(e.get("problem") or "").strip()
        if not problem:
            continue
        if (conv_id, problem) in existing:
            continue
        issues.append({
            "id": f"iss_{int(now)}_{uuid.uuid4().hex[:6]}",
            "conv_id": conv_id,
            "ts": now,
            "scene": scene or "",
            "severity": str(e.get("severity") or "medium"),
            "problem": problem,
            "evidence": str(e.get("evidence") or ""),
            "suggestion": str(e.get("suggestion") or ""),
            "status": "open",
            
            "issue_type": str(e.get("issue_type") or "prompt"),
        })
        existing.add((conv_id, problem))
        added += 1
    if added:
        save_issues(issues, data_dir)
    return added


def open_issues(data_dir: str | None = None) -> list[dict]:
    """全部待讨论（status=open）问题，按时间正序。"""
    return [i for i in load_issues(data_dir) if i.get("status") == "open"]


def mark_issues_by_conv(conv_ids: list[str], status: str, data_dir: str | None = None) -> int:
    """把指定会话的问题条目批量置状态（open→discussing / discussing→resolved/dismissed）。返回更新数。"""
    ids = set(conv_ids)
    issues = load_issues(data_dir)
    n = 0
    for i in issues:
        if i.get("conv_id") in ids and i.get("status") != status:
            i["status"] = status
            n += 1
    if n:
        save_issues(issues, data_dir)
    return n


def mark_issue(id: str, status: str, data_dir: str | None = None) -> bool:
    """按 id 置状态（resolved/dismissed）。返回是否找到并更新。"""
    issues = load_issues(data_dir)
    for i in issues:
        if i.get("id") == id and i.get("status") != status:
            i["status"] = status
            save_issues(issues, data_dir)
            return True
    return False
