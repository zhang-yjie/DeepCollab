import json
import logging
import os
import re
import shutil
import threading
import time
import uuid

from backend.config import get_data_dir
from backend.core.hidden_dirs import hide_meta_dir

logger = logging.getLogger(__name__)

KIND_TEMP = "temp"
KIND_DELIVERABLE = "deliverable"

MANIFEST_DIR_NAME = "temp_manifest"
MAX_AGE_S = 7 * 24 * 3600

AUTO_CLEANUP_AGE_S = 24 * 3600

GIT_TIMEOUT_S = 30
SLOW_STEP_S = 2.0
PROGRESS_INTERVAL_S = 5.0

KEEP_EXTENSIONS = frozenset({
    ".md", ".markdown", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt",
    ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".svg", ".ico",
    ".csv",
})

_BOOT_ID = uuid.uuid4().hex
_LOCK = threading.RLock()
_seen: set = set()


def boot_id() -> str:
    return _BOOT_ID


def manifest_dir() -> str:
    d = os.path.join(get_data_dir(), MANIFEST_DIR_NAME)
    os.makedirs(d, exist_ok=True)
    return d


def _safe_conv(conv_id) -> str:
    raw = str(conv_id or "").strip() or "_global"
    safe = "".join(c for c in raw if c.isalnum() or c in "-_")
    return safe or "_global"


def manifest_file(conv_id) -> str:
    return os.path.join(manifest_dir(), _safe_conv(conv_id) + ".jsonl")


def _norm(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def record(path, *, conv_id, kind=KIND_TEMP, tool="", workspace="", turn=None) -> bool:
    raw = str(path or "").strip()
    if not raw:
        return False
    full = os.path.abspath(raw)
    key = (_safe_conv(conv_id), str(kind or KIND_TEMP), _norm(full))
    with _LOCK:
        if key in _seen:
            return False
    entry = {
        "path": full,
        "kind": str(kind or KIND_TEMP),
        "tool": str(tool or ""),
        "conv_id": str(conv_id or ""),
        "workspace": str(workspace or ""),
        "turn": turn,
        "ts": time.time(),
        "boot_id": _BOOT_ID,
    }
    try:
        line = json.dumps(entry, ensure_ascii=False)
        with _LOCK:
            f = manifest_file(conv_id)
            with open(f, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            _seen.add(key)
        return True
    except Exception:
        return False


def record_many(paths, *, conv_id, kind=KIND_TEMP, tool="", workspace="",
                turn=None) -> int:
    """批量登记（本批条目合并为一次追加写入 + 一次 fsync）。返回实际写入条数。

    单条命令可能产出成百上千个文件，逐条 record 会逐条 fsync；清理端只依赖
    清单内容，不依赖写入次数，故合并写入。去重口径与 record 一致（进程内 _seen）。
    """
    now = time.time()
    items: list = []
    keys: list = []
    with _LOCK:
        for path in paths or ():
            raw = str(path or "").strip()
            if not raw:
                continue
            full = os.path.abspath(raw)
            key = (_safe_conv(conv_id), str(kind or KIND_TEMP), _norm(full))
            if key in _seen or key in keys:
                continue
            keys.append(key)
            items.append({
                "path": full,
                "kind": str(kind or KIND_TEMP),
                "tool": str(tool or ""),
                "conv_id": str(conv_id or ""),
                "workspace": str(workspace or ""),
                "turn": turn,
                "ts": now,
                "boot_id": _BOOT_ID,
            })
    if not items:
        return 0
    try:
        with _LOCK:
            f = manifest_file(conv_id)
            with open(f, "a", encoding="utf-8") as fh:
                for entry in items:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            _seen.update(keys)
        return len(items)
    except Exception:
        return 0


def read_entries(conv_id) -> list:
    try:
        f = manifest_file(conv_id)
    except Exception:
        return []
    if not os.path.isfile(f):
        return []
    latest: dict = {}
    try:
        with open(f, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
                if not isinstance(entry, dict) or not entry.get("path"):
                    continue
                k = (str(entry.get("kind") or KIND_TEMP), _norm(entry["path"]))
                prev = latest.get(k)
                if prev is None or float(entry.get("ts") or 0) >= float(prev.get("ts") or 0):
                    latest[k] = entry
    except Exception:
        return []
    return list(latest.values())


def read_paths(conv_id, kind=None) -> set:
    out: set = set()
    for entry in read_entries(conv_id):
        if kind is not None and str(entry.get("kind") or KIND_TEMP) != str(kind):
            continue
        out.add(str(entry["path"]))
    return out


def scan_orphans(*, skip_boot=None, conv_id=None, max_age_s=MAX_AGE_S,
                 existing_only=True) -> list:
    skip = _BOOT_ID if skip_boot is None else str(skip_boot)
    now = time.time()
    out: list = []
    try:
        names = sorted(os.listdir(manifest_dir()))
    except Exception:
        return out
    want = _safe_conv(conv_id) if conv_id is not None else None
    for name in names:
        if not name.endswith(".jsonl"):
            continue
        stem = name[:-6]
        if want is not None and stem != want:
            continue
        for entry in read_entries(stem):
            if str(entry.get("boot_id") or "") == skip:
                continue
            ts = float(entry.get("ts") or 0)
            if max_age_s and ts and now - ts > float(max_age_s):
                continue
            path = str(entry.get("path") or "")
            if not path:
                continue
            exists = os.path.isfile(path)
            if existing_only and not exists:
                continue
            item = dict(entry)
            item["conv_id"] = str(entry.get("conv_id") or stem)
            item["exists"] = exists
            out.append(item)
    return out


def temp_output_dir(workspace) -> str:
    return os.path.join(str(workspace or ""), ".deepcollab", "temp")


SNAPSHOT_DIR_NAME = "snapshot"


def is_snapshot_path(path) -> bool:
    norm = os.path.abspath(str(path or "")).replace("\\", "/").lower()
    return "/.deepcollab/temp/" in norm and "/snapshot/" in norm


def list_temp_dir(workspace) -> list:
    d = temp_output_dir(workspace)
    out: list = []
    if not d or not os.path.isdir(d):
        return out
    for cur, dirs, names in os.walk(d):
        for name in names:
            out.append(os.path.join(cur, name))
    return out


def _safe_seg(raw) -> str:
    return "".join(c for c in str(raw or "") if c.isalnum() or c in "-_")[:64]


_TEMP_NAME_RE = re.compile(
    r"^(?:tmp|temp|probe|scan|debug|dbg|dump|check|chk|scratch|repro|verify|snippet)(?:$|[_\-.0-9])",
    re.I,
)
_TEMP_EXT = frozenset({".tmp", ".bak", ".log", ".scratch", ".orig", ".rej", ".swp"})


def is_temp_artifact_name(name) -> bool:
    base = os.path.basename(str(name or ""))
    if not base:
        return False
    if base.startswith(("_", "~")):
        return True
    if os.path.splitext(base)[1].lower() in _TEMP_EXT:
        return True
    return bool(_TEMP_NAME_RE.match(base))


def is_system_temp_path(path) -> bool:
    full = os.path.abspath(str(path or ""))
    if not full:
        return False
    for key in ("TEMP", "TMP"):
        root = os.environ.get(key)
        if not root:
            continue
        try:
            if os.path.commonpath([full, os.path.abspath(root)]) == os.path.abspath(root):
                return True
        except ValueError:
            continue
    try:
        if os.path.commonpath([full, os.path.abspath("/tmp")]) == os.path.abspath("/tmp"):
            return True
    except ValueError:
        pass
    return False


def conv_scope(conv_id) -> str:
    return "conv-" + (_safe_seg(conv_id) or "global")


def turn_temp_dir(workspace, scope, turn_key) -> str:
    ws = str(workspace or "").strip()
    sc = _safe_seg(scope)
    tk = _safe_seg(turn_key) or "t"
    if not ws or not sc:
        return ""
    path = os.path.join(temp_output_dir(ws), sc, tk)
    try:
        os.makedirs(path, exist_ok=True)
        hide_meta_dir(path)
        return path
    except Exception:
        return ""


def clear_turn_dir(path) -> int:
    d = str(path or "")
    if not d or not os.path.isdir(d):
        return 0
    try:
        names = os.listdir(d)
    except Exception:
        return 0
    count = 0
    for name in names:
        target = os.path.join(d, name)
        try:
            if os.path.isdir(target):
                for _cur, _dirs, files in os.walk(target):
                    count += len(files)
                shutil.rmtree(target)
            else:
                count += 1
                os.remove(target)
        except Exception:
            continue
    return count


def begin_turn_temp(workspace, conv_id, instance_id="", turn_key="") -> tuple[str, str, str]:
    ws = str(workspace or "").strip()
    inst = _safe_seg(instance_id)
    scope = inst or conv_scope(conv_id)
    key = _safe_seg(turn_key) or "turn"
    path = turn_temp_dir(ws, scope, key)
    if path and not inst:
        clear_turn_dir(path)
    return path, scope, key


def relocate_temp_artifact(path, workspace, scope, turn_key) -> str:
    dest_dir = turn_temp_dir(workspace, scope, turn_key)
    if not dest_dir:
        return ""
    try:
        dest = os.path.join(dest_dir, os.path.basename(str(path)))
        if os.path.normcase(os.path.abspath(dest)) == os.path.normcase(os.path.abspath(str(path))):
            return ""
        if os.path.exists(dest):
            stem, ext = os.path.splitext(os.path.basename(str(path)))
            dest = os.path.join(dest_dir, f"{stem}-{int(time.time() * 1000)}{ext}")
        shutil.move(str(path), dest)
        return dest
    except Exception:
        return ""


def run_temp_dir(workspace, run_id, stage_id=None) -> str:
    ws = str(workspace or "").strip()
    rid = _safe_seg(run_id)
    if not ws or not rid:
        return ""
    path = os.path.join(temp_output_dir(ws), rid)
    sid = _safe_seg(stage_id)
    if sid:
        path = os.path.join(path, sid)
    try:
        os.makedirs(path, exist_ok=True)
        hide_meta_dir(path)
        return path
    except Exception:
        return ""


def purge_run_temp(workspace, run_id) -> int:
    ws = str(workspace or "").strip()
    rid = _safe_seg(run_id)
    if not ws or not rid:
        return 0
    root = os.path.abspath(temp_output_dir(ws))
    target = os.path.abspath(os.path.join(root, rid))
    if os.path.dirname(target) != root or not os.path.isdir(target):
        return 0
    count = 0
    try:
        for _cur, _dirs, names in os.walk(target):
            count += len(names)
        shutil.rmtree(target)
    except Exception:
        return 0
    try:
        if not os.listdir(root):
            os.rmdir(root)
    except Exception:
        pass
    return count


def purge_run_temp_ws(run_id, workspace="") -> int:
    ws = str(workspace or "")
    if not ws:
        try:
            from backend.core.context import workspace_var

            ws = str(workspace_var.get() or "")
        except Exception:
            ws = ""
    return purge_run_temp(ws, run_id)


def purge_conversation_temp(workspace, conv_id) -> int:
    return purge_run_temp(workspace, conv_scope(conv_id))


def mark_resolved(paths, *, conv_id) -> int:
    targets = {_norm(p) for p in (paths or []) if str(p or "").strip()}
    if not targets:
        return 0
    try:
        f = manifest_file(conv_id)
    except Exception:
        return 0
    if not os.path.isfile(f):
        return 0
    entries = read_entries(conv_id)
    kept = [e for e in entries if _norm(e.get("path") or "") not in targets]
    removed = len(entries) - len(kept)
    if removed <= 0:
        return 0
    tmp = f + ".tmp"
    try:
        with _LOCK:
            with open(tmp, "w", encoding="utf-8") as fh:
                for entry in kept:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, f)
            for k in list(_seen):
                if k[0] == _safe_conv(conv_id) and k[2] in targets:
                    _seen.discard(k)
        return removed
    except Exception:
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return 0


def orphan_report(*, max_age_s=MAX_AGE_S) -> dict:
    report: dict = {}
    for item in scan_orphans(max_age_s=max_age_s):
        if str(item.get("kind") or KIND_TEMP) != KIND_TEMP:
            continue
        conv = str(item.get("conv_id") or "_global")
        report.setdefault(conv, []).append(str(item.get("path") or ""))
    return {conv: sorted(paths) for conv, paths in report.items()}


def drop(conv_id) -> bool:
    try:
        f = manifest_file(conv_id)
        if os.path.isfile(f):
            os.remove(f)
        with _LOCK:
            for k in list(_seen):
                if k[0] == _safe_conv(conv_id):
                    _seen.discard(k)
        return True
    except Exception:
        return False


def keep_by_extension(path) -> bool:
    return os.path.splitext(str(path or ""))[1].lower() in KEEP_EXTENSIONS


def git_root_of(path) -> str:
    cur = os.path.dirname(os.path.abspath(str(path or "")))
    for _ in range(12):
        if os.path.isdir(os.path.join(cur, ".git")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return ""


_git_tracked_cache: dict = {}


def _tracked_in_repo(root) -> set:
    import subprocess

    key = _norm(root)
    cached = _git_tracked_cache.get(key)
    if cached is not None:
        return cached
    tracked: set = set()
    started = time.perf_counter()
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            capture_output=True, timeout=GIT_TIMEOUT_S,
            stdin=subprocess.DEVNULL,
        )
        if proc.returncode == 0:
            for raw in proc.stdout.decode("utf-8", "ignore").split("\0"):
                if raw:
                    tracked.add(_norm(os.path.join(str(root), raw.replace("/", os.sep))))
        else:
            logger.warning(
                "temp_manifest: git ls-files 非零退出 repo=%s code=%s stderr=%s",
                root, proc.returncode,
                (proc.stderr or b"").decode("utf-8", "ignore")[:200],
            )
    except subprocess.TimeoutExpired:
        tracked = set()
        logger.warning(
            "temp_manifest: git ls-files 超时 %ss repo=%s（该仓库按未跟踪处理）",
            GIT_TIMEOUT_S, root,
        )
    except Exception as e:
        tracked = set()
        logger.warning("temp_manifest: git ls-files 异常 repo=%s: %r", root, e)
    spent = (time.perf_counter() - started) * 1000
    if spent >= SLOW_STEP_S * 1000:
        logger.warning("temp_manifest: git ls-files 耗时 %.0fms repo=%s", spent, root)
    _git_tracked_cache[key] = tracked
    return tracked


def is_git_tracked(path) -> bool:
    root = git_root_of(path)
    if not root:
        return False
    return _norm(path) in _tracked_in_repo(root)


def iter_all_entries(conv_id=None) -> list:
    out: list = []
    try:
        names = sorted(os.listdir(manifest_dir()))
    except Exception:
        return out
    want = _safe_conv(conv_id) if conv_id is not None else None
    for name in names:
        if not name.endswith(".jsonl"):
            continue
        stem = name[:-6]
        if want is not None and stem != want:
            continue
        for entry in read_entries(stem):
            item = dict(entry)
            item["conv_id"] = stem
            out.append(item)
    return out


def deliverable_paths(entries=None) -> set:
    out: set = set()
    for entry in (entries if entries is not None else iter_all_entries()):
        if str(entry.get("kind") or KIND_TEMP) != KIND_DELIVERABLE:
            continue
        out.add(_norm(entry.get("path") or ""))
    return out


def _log_progress(state, fmt, *args) -> None:
    now = time.time()
    if now - float(state.get("ts") or 0.0) < PROGRESS_INTERVAL_S:
        return
    state["ts"] = now
    logger.info("temp_manifest: " + fmt, *args)


def _cleanup_temp_dirs(workspaces, *, max_age_s, dry_run, removed, failed, seen) -> None:
    now = time.time()
    targets = sorted({str(w or "") for w in workspaces})
    state = {"ts": 0.0}
    for idx, ws in enumerate(targets, 1):
        if not ws:
            continue
        _log_progress(state, "临时目录 %d/%d 当前工作区 %s", idx, len(targets), ws)
        ws_started = time.perf_counter()
        for path in list_temp_dir(ws):
            _log_progress(state, "临时目录 %d/%d 当前文件 %s", idx, len(targets), path)
            try:
                key = _norm(path)
                if key in seen or keep_by_extension(path):
                    continue
                if is_snapshot_path(path):
                    continue
                if max_age_s and now - os.path.getmtime(path) <= float(max_age_s):
                    continue
                seen.add(key)
                if not dry_run:
                    os.remove(path)
                removed.append(path)
            except Exception as e:
                failed.append({"path": path, "reason": str(e)})
        ws_spent = (time.perf_counter() - ws_started) * 1000
        if ws_spent >= SLOW_STEP_S * 1000:
            logger.warning(
                "temp_manifest: 工作区临时目录遍历耗时 %.0fms ws=%s", ws_spent, ws)
        if dry_run:
            continue
        root = temp_output_dir(ws)
        if not os.path.isdir(root):
            continue
        root_abs = os.path.abspath(root)
        for cur, _dirs, _names in os.walk(root, topdown=False):
            if os.path.abspath(cur) == root_abs:
                continue
            try:
                os.rmdir(cur)
            except OSError:
                pass


def auto_cleanup(*, max_age_s=AUTO_CLEANUP_AGE_S, dry_run=False, conv_id=None,
                 workspace=None) -> dict:
    all_started = time.perf_counter()
    state = {"ts": 0.0}
    logger.info(
        "temp_manifest.auto_cleanup: 开始 dry_run=%s conv=%s workspace=%s",
        bool(dry_run), conv_id, workspace,
    )
    step = time.perf_counter()
    entries = iter_all_entries(conv_id)
    logger.info(
        "temp_manifest.auto_cleanup: 读取清单 %d 条，耗时 %.0fms",
        len(entries), (time.perf_counter() - step) * 1000,
    )
    step = time.perf_counter()
    protected = deliverable_paths()
    logger.info(
        "temp_manifest.auto_cleanup: 读取交付物登记 %d 条，耗时 %.0fms",
        len(protected), (time.perf_counter() - step) * 1000,
    )
    now = time.time()
    removed: list = []
    failed: list = []
    kept = {"deliverable": 0, "document": 0, "fresh": 0, "missing": 0, "tracked": 0}
    by_conv: dict = {}
    counted: set = set()
    git_ms = 0.0
    total = len(entries)
    for idx, entry in enumerate(entries, 1):
        _log_progress(state, "分类进度 %d/%d 当前 %s", idx, total, entry.get("path"))
        if str(entry.get("kind") or KIND_TEMP) != KIND_TEMP:
            continue
        path = str(entry.get("path") or "")
        if not path:
            continue
        key = _norm(path)
        if key in counted:
            continue
        counted.add(key)
        if key in protected:
            kept["deliverable"] += 1
            continue
        if keep_by_extension(path):
            kept["document"] += 1
            continue
        if not os.path.isfile(path):
            kept["missing"] += 1
            by_conv.setdefault(str(entry.get("conv_id") or "_global"), []).append(path)
            continue
        git_started = time.perf_counter()
        tracked = is_git_tracked(path)
        git_ms += (time.perf_counter() - git_started) * 1000
        if tracked:
            kept["tracked"] += 1
            continue
        ts = float(entry.get("ts") or 0)
        if ts and max_age_s and now - ts <= float(max_age_s):
            kept["fresh"] += 1
            continue
        if dry_run:
            removed.append(path)
            continue
        try:
            os.remove(path)
        except Exception as e:
            failed.append({"path": path, "reason": str(e)})
            continue
        removed.append(path)
        by_conv.setdefault(str(entry.get("conv_id") or "_global"), []).append(path)

    logger.info(
        "temp_manifest.auto_cleanup: 分类完成 扫描=%d 删除=%d 保留=%s git耗时=%.0fms",
        len(counted), len(removed), kept, git_ms,
    )

    workspaces = [e.get("workspace") for e in entries]
    if workspace:
        workspaces.append(workspace)
    ws_all = {str(w or "") for w in workspaces}
    step = time.perf_counter()
    logger.info("temp_manifest.auto_cleanup: 开始遍历临时目录 工作区=%d", len(ws_all))
    _cleanup_temp_dirs(
        workspaces,
        max_age_s=max_age_s, dry_run=dry_run, removed=removed, failed=failed,
        seen=counted,
    )
    logger.info(
        "temp_manifest.auto_cleanup: 遍历临时目录完成，耗时 %.0fms",
        (time.perf_counter() - step) * 1000,
    )

    step = time.perf_counter()
    if not dry_run:
        for conv, paths in by_conv.items():
            mark_resolved(paths, conv_id=conv)
    logger.info(
        "temp_manifest.auto_cleanup: 回写清单 %d 个会话，耗时 %.0fms",
        len(by_conv), (time.perf_counter() - step) * 1000,
    )
    result = {
        "dry_run": bool(dry_run),
        "scanned": len(counted),
        "deleted": removed,
        "failed": failed,
        "kept": kept,
    }
    logger.info(
        "temp_manifest.auto_cleanup: 完成 总耗时 %.0fms",
        (time.perf_counter() - all_started) * 1000,
    )
    return result

def cleanup_startup_report(*, max_age_s=AUTO_CLEANUP_AGE_S) -> str:
    try:
        res = auto_cleanup(max_age_s=max_age_s)
    except Exception as e:
        return f"临时文件自动整理跳过: {e}"
    deleted = len(res.get("deleted") or [])
    failed = len(res.get("failed") or [])
    if not deleted and not failed:
        return "临时文件自动整理: 无需处理"
    return f"临时文件自动整理: 已清理 {deleted} 个过程产物，失败 {failed} 个"
