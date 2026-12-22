"""orchestration/verification.py — 验收新鲜度基础设施（§验收设计 v2）。

C3：步骤定义哈希 + 计划差量合并（normalize_step_definition / definition_hash /
merge_plans 纯函数）；C4：文件指纹 / mutation journal / 新鲜度检查。

三条原则（专家评审确认）：
- 进度是事件，不是终止条件；
- 失败是可恢复状态，不是新任务入口；
- 验收有效性由步骤定义 + 真实文件内容决定，不由当前轮次的工具调用记录决定。
"""

import hashlib
import json
import os
import threading
import time
from typing import Any, Optional


# ---------------------------------------------------------------- C3 步骤定义哈希

def normalize_step_definition(item: Any) -> str:
    """步骤定义规范化：{step, verifiable, tests} 去首尾空白、\\r\\n→\\n、tests 保序。

    规范化固定（不去空白内缩进、不改大小写）；tests 顺序属于定义——顺序变化
    视为定义变化，保守失效（代价是可接受的多跑一次）。空 tests 与缺省一致。
    """
    if not isinstance(item, dict):
        item = {"step": str(item or "")}
    step = str(item.get("step") or "").replace("\r\n", "\n").strip()
    verifiable = str(item.get("verifiable") or "").replace("\r\n", "\n").strip()
    tests = []
    for t in (item.get("tests") or []):
        s = str(t or "").replace("\r\n", "\n").strip()
        if s:
            tests.append(s)
    return json.dumps(
        {"step": step, "verifiable": verifiable, "tests": tests},
        ensure_ascii=False,
        sort_keys=True,
    )


def definition_hash(item: Any) -> str:
    """步骤定义指纹：sha256(canonical_json({step, verifiable, tests}))。"""
    return hashlib.sha256(normalize_step_definition(item).encode("utf-8")).hexdigest()


def merge_plans(old_plan: list, new_plan: list) -> list:
    """计划差量合并（§3.3 匹配优先级：step_key > 同 id 且定义哈希相同 > 唯一
    definition_hash > 歧义保守失效）。

    - 定义不变的步骤保留 done/verification（含重排——id 变化不影响）；
    - 定义变化仅该步骤失效（verification 置 status=stale + invalidation_reason，
      不物理删除，原 task_id/ref 保留可查）；
    - 新增步骤无验收记录；删除步骤验收随删；
    - 匹配歧义（多个旧步骤同哈希/同 step_key）保守失效
      （invalidation_reason=ambiguous_step_match）。
    """
    old_items = [o for o in (old_plan or []) if isinstance(o, dict)]
    old_by_key: dict = {}
    old_by_hash: dict = {}
    new_key_counts: dict = {}
    for o in old_items:
        h = definition_hash(o)
        old_by_hash.setdefault(h, []).append(o)
        k = str(o.get("step_key") or "").strip()
        if k:
            old_by_key.setdefault(k, []).append(o)
    for item in (new_plan or []):
        if isinstance(item, dict):
            key = str(item.get("step_key") or "").strip()
            if key:
                new_key_counts[key] = new_key_counts.get(key, 0) + 1

    merged = []
    consumed: set[int] = set()
    for item in (new_plan or []):
        if not isinstance(item, dict):
            merged.append(item)
            continue
        item = dict(item)
        h = definition_hash(item)
        matched = None
        invalidation = ""

        # 1) step_key 精确匹配（显式身份锚点，最高优先）
        k = str(item.get("step_key") or "").strip()
        if k and k in old_by_key:
            cands = [c for c in old_by_key[k] if id(c) not in consumed]
            same_hash = [c for c in cands if definition_hash(c) == h]
            if new_key_counts.get(k) != 1 or len(cands) != 1:
                invalidation = "ambiguous_step_match"
            elif len(same_hash) == 1:
                matched = same_hash[0]
            elif len(cands) == 1:
                matched = cands[0]
                invalidation = "step_definition_changed"

        # 2) 同 id 且定义哈希相同
        if matched is None:
            oid = item.get("id")
            _same_hash_cands = [c for c in old_by_hash.get(h, []) if id(c) not in consumed]
            if len(_same_hash_cands) == 1:
                for o in old_items:
                    if o.get("id") == oid and definition_hash(o) == h:
                        matched = o
                        break

        # 3) 唯一 definition_hash（重排/改 id 但定义未变 → 跟随保留）
        if matched is None:
            cands = [c for c in old_by_hash.get(h, []) if id(c) not in consumed]
            if len(cands) == 1:
                matched = cands[0]
            elif len(cands) > 1:
                invalidation = invalidation or "ambiguous_step_match"

        # 4) 同 id 但定义变化（同位置修订）→ 仅该步骤失效
        if matched is None:
            oid = item.get("id")
            for o in old_items:
                if id(o) in consumed:
                    continue
                if o.get("id") == oid:
                    matched = o
                    invalidation = invalidation or "step_definition_changed"
                    break

        if matched is not None:
            consumed.add(id(matched))
            if not invalidation:
                if matched.get("done"):
                    item["done"] = True
                if isinstance(matched.get("verification"), dict):
                    item["verification"] = matched["verification"]
            else:
                item["done"] = False
                verif = matched.get("verification")
                if isinstance(verif, dict):
                    item["verification"] = {
                        **verif,
                        "status": "stale",
                        "invalidation_reason": invalidation,
                        "stale_at": time.time(),
                        "changed_paths": [],
                    }
        item.setdefault("done", False)
        if matched is None:
            item.pop("verification", None)
        merged.append(item)
    return merged


# ---------------------------------------------------------------- C4 文件指纹

def _norm_ws_path(path: str, workspace: str) -> str:
    """统一到工作区绝对路径并平台归一化（Windows 大小写/分隔符）。"""
    p = str(path or "").strip()
    if not p:
        return ""
    if not os.path.isabs(p):
        p = os.path.join(workspace or os.getcwd(), p)
    return os.path.normcase(os.path.abspath(p))


def _path_within(target: str, root: str, workspace: str) -> bool:
    """target 是否在 root（文件/目录/未存在的拟建路径）之下。"""
    t = _norm_ws_path(target, workspace)
    r = _norm_ws_path(root, workspace)
    if not t or not r:
        return False
    if t == r:
        return True
    return t.startswith(r + os.sep)


def fingerprint_file(path: str, workspace: str = "") -> dict:
    """单路径指纹：{path, state: present/missing/dir/link_escape/error, sha256, size, mtime}。

    符号链接逃逸拒绝：link 真实目标在工作区外 → state=link_escape（不跟随、不哈希）。
    mtime/size 只作「是否需要重算 SHA-256」的性能缓存，不作最终判定。
    """
    p = _norm_ws_path(path, workspace)
    if not p:
        return {"path": p, "state": "missing", "sha256": "", "size": 0, "mtime": 0}
    if not os.path.exists(p):
        return {"path": p, "state": "missing", "sha256": "", "size": 0, "mtime": 0}
    _is_link = os.path.islink(p)
    if not _is_link and hasattr(os.path, "isjunction"):
        try:
            _is_link = _is_link or os.path.isjunction(p)
        except Exception:
            _is_link = _is_link or False
    if _is_link:
        real = os.path.normcase(os.path.realpath(p))
        ws_real = os.path.normcase(os.path.realpath(workspace)) if workspace else os.path.normcase(os.path.abspath(os.getcwd()))
        if workspace and not (real == ws_real or real.startswith(ws_real + os.sep)):
            return {"path": p, "state": "link_escape", "sha256": "", "size": 0, "mtime": 0}
    if os.path.isdir(p):
        try:
            manifest = []
            total_size = 0
            for root, dirs, files in os.walk(p, followlinks=False):
                dirs.sort()
                files.sort()
                for name in files:
                    child = os.path.join(root, name)
                    child_fp = fingerprint_file(child, workspace)
                    if child_fp.get("state") != "present":
                        return {
                            "path": p, "state": "error", "sha256": "", "size": 0,
                            "mtime": 0, "error": f"directory_child_{child_fp.get('state')}",
                        }
                    rel = os.path.relpath(child, p).replace(os.sep, "/")
                    manifest.append([rel, child_fp["sha256"], child_fp["size"]])
                    total_size += int(child_fp["size"])
            encoded = json.dumps(manifest, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            return {
                "path": p, "state": "dir", "sha256": hashlib.sha256(encoded).hexdigest(),
                "size": total_size, "mtime": float(os.stat(p).st_mtime),
            }
        except Exception as e:
            return {"path": p, "state": "error", "sha256": "", "size": 0, "mtime": 0, "error": str(e)}
    try:
        sha = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                sha.update(chunk)
        st = os.stat(p)
        return {
            "path": p, "state": "present",
            "sha256": sha.hexdigest(), "size": int(st.st_size), "mtime": float(st.st_mtime),
        }
    except Exception as e:
        return {"path": p, "state": "error", "sha256": "", "size": 0, "mtime": 0, "error": str(e)}


def fingerprint_targets(targets: list, workspace: str = "") -> dict:
    """批量指纹：{norm_path: fingerprint}；目录条目记录 state=dir（journal 判定用路径前缀）。"""
    out = {}
    for t in targets or []:
        fp = fingerprint_file(t, workspace)
        if fp.get("path"):
            out[fp["path"]] = fp
    return out


# ---------------------------------------------------------------- C4 mutation journal

def _journal_default_path() -> str:
    from backend.config import get_data_dir

    return os.path.join(get_data_dir(), "mutations", "journal.jsonl")


_JOURNAL_GUARD = threading.Lock()
_JOURNAL_LOCKS: dict[str, threading.RLock] = {}
_JOURNAL_FAILURES: set[str] = set()


def _journal_lock_for(path: str) -> threading.RLock:
    normalized = os.path.normcase(os.path.abspath(path))
    with _JOURNAL_GUARD:
        lock = _JOURNAL_LOCKS.get(normalized)
        if lock is None:
            lock = threading.RLock()
            _JOURNAL_LOCKS[normalized] = lock
        return lock


class MutationJournal:
    """mutation journal：写工具的真实写目标流水（追加 + flush，不做每次 fsync）。

    条目：{seq(全局单调), ts, conv_id, tool, targets:[norm paths]}；
    进程内 threading.Lock 保证 seq 分配与追加原子；跨进程不保证（单进程服务假设）。
    """

    def __init__(self, path: str = ""):
        self.path = path or _journal_default_path()
        self._lock = _journal_lock_for(self.path)

    def _load_max_seq(self) -> int:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                m = 0
                for line in f:
                    try:
                        s = int(json.loads(line).get("seq") or 0)
                    except Exception:
                        s = 0
                    m = max(m, s)
                return m
        except FileNotFoundError:
            return 0
        except Exception:
            return 0

    def append(self, conv_id: str, tool_name: str, targets: list, workspace: str = "") -> int | None:
        """追加一条写操作记录；成功返回全局单调 seq，落盘失败返回 None。"""
        norm = []
        for t in targets or []:
            p = _norm_ws_path(t, workspace)
            if p:
                norm.append(p)
        with self._lock:
            seq = self._load_max_seq() + 1
            d = os.path.dirname(self.path)
            try:
                os.makedirs(d, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(json.dumps({
                        "seq": seq,
                        "ts": time.time(),
                        "conv_id": str(conv_id or ""),
                        "tool": str(tool_name or ""),
                        "targets": norm,
                    }, ensure_ascii=False) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
                _JOURNAL_FAILURES.discard(os.path.normcase(os.path.abspath(self.path)))
                return seq
            except Exception as e:
                _JOURNAL_FAILURES.add(os.path.normcase(os.path.abspath(self.path)))
                logger_warn("mutation journal append failed: %s: %s", self.path, e)
                return None

    def healthy(self) -> bool:
        return os.path.normcase(os.path.abspath(self.path)) not in _JOURNAL_FAILURES

    def read_since(self, seq: int = 0) -> list:
        out = []
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                for line in f:
                    try:
                        e = json.loads(line)
                    except Exception:
                        continue
                    try:
                        if int(e.get("seq") or 0) > int(seq):
                            out.append(e)
                    except (TypeError, ValueError):
                        continue
        except FileNotFoundError:
            pass
        except Exception:
            pass
        return out

    def max_seq(self) -> int:
        entries = self.read_since(0)
        m = 0
        for e in entries:
            try:
                m = max(m, int(e.get("seq") or 0))
            except (TypeError, ValueError):
                continue
        return m


def logger_warn(msg: str, *args) -> None:
    import logging

    logging.getLogger(__name__).warning(msg, *args)


# ---------------------------------------------------------------- C4 新鲜度检查

def check_verification_freshness(verification: Optional[dict], *,
                                 workspace: str = "",
                                 mutation_seq: int = 0,
                                 journal: Optional[MutationJournal] = None) -> tuple:
    """验收新鲜度检查：返回 (fresh, reason, changed_paths)。

    - 旧版记录（仅 patch_keys 无 definition_hash/files）→ (False, "legacy_unverifiable", [])；
    - status=stale → (False, invalidation_reason, changed_paths)；
    - files 指纹重算：SHA-256/状态变化 → (False, "file_changed", changed_paths)；
    - journal 增量（seq > mutation_seq）命中 watch 目标 → (False, "journal_hit", 命中路径)。
    """
    if not isinstance(verification, dict):
        return False, "no_verification", []
    if verification.get("status") == "stale":
        return False, str(verification.get("invalidation_reason") or "stale"), list(verification.get("changed_paths") or [])
    if "patch_keys" in verification and not verification.get("definition_hash"):
        return False, "legacy_unverifiable", []
    files = verification.get("files")
    if isinstance(files, dict) and files:
        changed = []
        for path, snap in files.items():
            cur = fingerprint_file(path, workspace)
            if snap.get("state") == "present":
                if cur.get("state") != "present" or cur.get("sha256") != snap.get("sha256"):
                    changed.append(path)
            elif snap.get("state") == "missing":
                if cur.get("state") == "present":
                    changed.append(path)
            elif snap.get("state") == "dir":
                if cur.get("state") != "dir" or cur.get("sha256") != snap.get("sha256"):
                    changed.append(path)
            else:
                changed.append(path)
        if changed:
            return False, "file_changed", changed
    watch_roots = list(verification.get("watch_roots") or [])
    if watch_roots:
        j = journal or MutationJournal()
        if not j.healthy():
            return False, "journal_unreliable", []
        hits = []
        for entry in j.read_since(mutation_seq):
            for t in entry.get("targets") or []:
                for root in watch_roots:
                    if _path_within(t, root, workspace):
                        hits.append(t)
                        break
        if hits:
            return False, "journal_hit", sorted(set(hits))
    return True, "", []
