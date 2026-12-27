import hashlib
import json
import os
import time
import uuid

from backend.core.context import (
    config_var,
    parent_conv_id_var,
    temp_scope_var,
    workspace_var,
)
from backend.core.hidden_dirs import hide_meta_dir

TEMP_SUBDIR = os.path.join(".deepcollab", "temp")
SNAPSHOT_DIR_NAME = "snapshot"
BLOB_SUBDIR = "blobs"
BATCH_SUBDIR = "batches"

DEFAULT_KEEP_BATCHES = 30
DEFAULT_MAX_MB = 300
DEFAULT_MAX_FILE_MB = 8

EXCLUDE_TOP_DIRS = {".git", ".deepcollab", "__pycache__", "node_modules", ".venv", ".mypy_cache"}


def _guards(cfg: dict | None = None) -> dict:
    source = cfg if cfg is not None else (config_var.get() or {})
    return (source or {}).get("guards") or {}


def _num(guards: dict, key: str, default, cast=int):
    raw = guards.get(key)
    if raw is None:
        return default
    try:
        return cast(raw)
    except (TypeError, ValueError):
        return default


def enabled(cfg: dict | None = None) -> bool:
    raw = _guards(cfg).get("file_snapshot_enabled")
    return True if raw is None else bool(raw)


def keep_batches(cfg: dict | None = None) -> int:
    return max(1, _num(_guards(cfg), "file_snapshot_keep", DEFAULT_KEEP_BATCHES))


def max_total_bytes(cfg: dict | None = None) -> int:
    return max(1, _num(_guards(cfg), "file_snapshot_max_mb", DEFAULT_MAX_MB)) * 1024 * 1024


def max_file_bytes(cfg: dict | None = None) -> int:
    return max(1, _num(_guards(cfg), "file_snapshot_max_file_mb", DEFAULT_MAX_FILE_MB)) * 1024 * 1024


def _workspace(workspace: str | None = None) -> str:
    return os.path.abspath(str(workspace or workspace_var.get() or ""))


def scope_id(explicit: str | None = None) -> str:
    raw = str(explicit or "").strip()
    if not raw:
        raw = str(temp_scope_var.get() or "").strip()
    if not raw:
        from backend.core import temp_manifest

        raw = temp_manifest.conv_scope(parent_conv_id_var.get() or "")
    safe = "".join(c for c in raw if c.isalnum() or c in "-_")[:64]
    return safe or "global"


def root_dir(workspace: str | None = None, scope: str | None = None) -> str:
    ws = _workspace(workspace)
    return os.path.join(ws, TEMP_SUBDIR, scope_id(scope), SNAPSHOT_DIR_NAME) if ws else ""


def _blob_path(root: str, digest: str) -> str:
    return os.path.join(root, BLOB_SUBDIR, digest[:2], digest)


def _batch_dir(root: str, batch_id: str) -> str:
    return os.path.join(root, BATCH_SUBDIR, batch_id)


def _manifest_path(root: str, batch_id: str) -> str:
    return os.path.join(_batch_dir(root, batch_id), "manifest.json")


def _write_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _read_manifest(root: str, batch_id: str) -> dict | None:
    if not root or not batch_id:
        return None
    path = _manifest_path(root, batch_id)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    data.setdefault("files", [])
    return data


def _put_blob(root: str, data: bytes) -> str:
    digest = hashlib.sha256(data).hexdigest()
    path = _blob_path(root, digest)
    if not os.path.isfile(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    return digest


def _get_blob(root: str, digest: str) -> bytes:
    with open(_blob_path(root, digest), "rb") as f:
        return f.read()


def _iter_manifests(root: str) -> list[dict]:
    out: list[dict] = []
    base = os.path.join(root, BATCH_SUBDIR)
    try:
        names = os.listdir(base)
    except Exception:
        return out
    for name in names:
        data = _read_manifest(root, name)
        if data:
            out.append(data)
    return out


def _blobs_size(root: str) -> int:
    total = 0
    base = os.path.join(root, BLOB_SUBDIR)
    for cur, _dirs, names in os.walk(base):
        for name in names:
            try:
                total += os.path.getsize(os.path.join(cur, name))
            except OSError:
                continue
    return total


def _gc_blobs(root: str, survivors: list[dict]) -> int:
    alive = {entry.get("blob") for m in survivors for entry in m.get("files") or []}
    alive = {d for d in alive if d}
    removed = 0
    base = os.path.join(root, BLOB_SUBDIR)
    for cur, _dirs, names in os.walk(base, topdown=False):
        for name in names:
            if name.endswith(".tmp"):
                try:
                    os.remove(os.path.join(cur, name))
                except OSError:
                    pass
                continue
            if name in alive:
                continue
            try:
                os.remove(os.path.join(cur, name))
                removed += 1
            except OSError:
                continue
        try:
            if cur != base and not os.listdir(cur):
                os.rmdir(cur)
        except OSError:
            pass
    return removed


def _remove_batch(root: str, batch_id: str) -> bool:
    path = _batch_dir(root, batch_id)
    try:
        for name in os.listdir(path):
            os.remove(os.path.join(path, name))
        os.rmdir(path)
        return True
    except OSError:
        return False


def prune(workspace: str | None = None, cfg: dict | None = None,
          scope: str | None = None) -> dict:
    root = root_dir(workspace, scope)
    if not root or not os.path.isdir(root):
        return {"removed": [], "kept": 0}
    manifests = sorted(_iter_manifests(root), key=lambda m: m.get("created_at") or 0, reverse=True)
    keep = keep_batches(cfg)
    limit = max_total_bytes(cfg)
    survivors = manifests[:keep]
    removed: list = []
    for stale in manifests[keep:]:
        if _remove_batch(root, str(stale.get("id") or "")):
            removed.append(stale.get("id"))
    while len(survivors) > 1 and _blobs_size(root) > limit:
        stale = survivors.pop()
        if _remove_batch(root, str(stale.get("id") or "")):
            removed.append(stale.get("id"))
    _gc_blobs(root, survivors)
    return {"removed": removed, "kept": len(survivors)}


def begin_batch(tool: str = "", conv_id: str = "", workspace: str | None = None,
                cfg: dict | None = None, scope: str | None = None) -> str | None:
    if not enabled(cfg):
        return None
    root = root_dir(workspace, scope)
    if not root:
        return None
    try:
        os.makedirs(os.path.join(root, BATCH_SUBDIR), exist_ok=True)
        hide_meta_dir(root)
    except OSError:
        return None
    batch_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    data = {
        "id": batch_id,
        "created_at": time.time(),
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "tool": str(tool or ""),
        "conv_id": str(conv_id or ""),
        "scope": scope_id(scope),
        "workspace": _workspace(workspace),
        "files": [],
    }
    try:
        _write_json(_manifest_path(root, batch_id), data)
    except OSError:
        return None
    return batch_id


def capture(batch_id: str | None, abs_path: str, action: str = "modify",
            workspace: str | None = None, cfg: dict | None = None,
            scope: str | None = None) -> dict:
    if not batch_id:
        return {"ok": True, "skipped": "disabled"}
    root = root_dir(workspace, scope)
    ws = _workspace(workspace)
    if not root or not ws:
        return {"ok": False, "reason": "工作区未设置"}
    full = os.path.abspath(str(abs_path or ""))
    try:
        if os.path.commonpath([full, ws]) != ws:
            return {"ok": False, "reason": "目标不在工作区内"}
    except ValueError:
        return {"ok": False, "reason": "目标不在工作区内"}
    rel = os.path.relpath(full, ws).replace("\\", "/")
    if rel.split("/")[0].lower() in EXCLUDE_TOP_DIRS:
        return {"ok": True, "skipped": "excluded"}

    manifest = _read_manifest(root, batch_id)
    if manifest is None:
        manifest = {
            "id": batch_id,
            "created_at": time.time(),
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "tool": "",
            "conv_id": "",
            "scope": scope_id(scope),
            "workspace": ws,
            "files": [],
        }
    files = manifest.get("files")
    if not isinstance(files, list):
        files = []
        manifest["files"] = files
    for item in files:
        if item.get("path") == rel:
            return {"ok": True, "skipped": "already", "entry": item}

    entry = {"path": rel, "action": action, "blob": None, "size": 0, "existed": False}
    if os.path.isfile(full):
        try:
            size = os.path.getsize(full)
        except OSError as e:
            return {"ok": False, "reason": f"读取 {rel} 失败: {e}"}
        limit = max_file_bytes(cfg)
        if size > limit:
            return {"ok": False, "reason": f"{rel} 有 {size} 字节，超过单文件快照上限 {limit} 字节"}
        try:
            with open(full, "rb") as f:
                data = f.read()
        except OSError as e:
            return {"ok": False, "reason": f"读取 {rel} 失败: {e}"}
        try:
            entry["blob"] = _put_blob(root, data)
        except OSError as e:
            return {"ok": False, "reason": f"写入快照失败: {e}"}
        entry["size"] = len(data)
        entry["existed"] = True
    else:
        entry["action"] = "create"
    files.append(entry)
    try:
        _write_json(_manifest_path(root, batch_id), manifest)
    except OSError as e:
        return {"ok": False, "reason": f"写入快照清单失败: {e}"}
    return {"ok": True, "entry": entry}


def commit_batch(batch_id: str | None, workspace: str | None = None, cfg: dict | None = None,
                 scope: str | None = None) -> dict:
    if not batch_id:
        return {"empty": True, "pruned": {}}
    root = root_dir(workspace, scope)
    manifest = _read_manifest(root, batch_id)
    if manifest is not None and not manifest.get("files"):
        _remove_batch(root, batch_id)
        return {"empty": True, "pruned": {}}
    return {"empty": False, "pruned": prune(workspace=workspace, cfg=cfg, scope=scope)}


def list_batches(workspace: str | None = None, limit: int = 20,
                 scope: str | None = None) -> list[dict]:
    root = root_dir(workspace, scope)
    if not root:
        return []
    manifests = sorted(_iter_manifests(root), key=lambda m: m.get("created_at") or 0, reverse=True)
    out: list[dict] = []
    for m in manifests[:max(1, int(limit or 20))]:
        out.append({
            "id": m.get("id"),
            "time": m.get("time"),
            "tool": m.get("tool"),
            "conv_id": m.get("conv_id"),
            "scope": m.get("scope"),
            "file_count": len(m.get("files") or []),
            "paths": [f.get("path") for f in m.get("files") or []],
        })
    return out


def describe_batch(batch_id: str, workspace: str | None = None,
                   scope: str | None = None) -> dict | None:
    root = root_dir(workspace, scope)
    return _read_manifest(root, batch_id)


def restore_batch(batch_id: str, only: list[str] | None = None, workspace: str | None = None,
                  cfg: dict | None = None, scope: str | None = None) -> dict:
    root = root_dir(workspace, scope)
    ws = _workspace(workspace)
    manifest = _read_manifest(root, batch_id)
    if not manifest:
        return {"ok": False, "reason": f"快照批次不存在: {batch_id}", "restored": [], "failed": []}
    wanted = [str(p).replace("\\", "/").strip().lstrip("/") for p in (only or []) if str(p).strip()]
    targets = [f for f in manifest.get("files") or [] if not wanted or f.get("path") in wanted]
    if wanted:
        missing = [p for p in wanted if p not in {f.get("path") for f in targets}]
        if missing:
            return {"ok": False, "reason": "批次内不存在这些文件: " + ", ".join(missing),
                    "restored": [], "failed": []}
    if not targets:
        return {"ok": False, "reason": "批次内没有可恢复的文件", "restored": [], "failed": []}

    safety_id = begin_batch(tool="restore", workspace=ws, cfg=cfg, scope=scope)
    restored: list = []
    failed: list = []
    for item in targets:
        rel = str(item.get("path") or "")
        full = os.path.abspath(os.path.join(ws, rel))
        try:
            inside = os.path.commonpath([full, ws]) == ws
        except ValueError:
            inside = False
        if not inside:
            failed.append({"path": rel, "reason": "路径越界，已拒绝"})
            continue
        if safety_id:
            capture(safety_id, full, action="modify", workspace=ws, cfg=cfg, scope=scope)
        try:
            blob = item.get("blob")
            if blob:
                data = _get_blob(root, blob)
                os.makedirs(os.path.dirname(full) or ".", exist_ok=True)
                with open(full, "wb") as f:
                    f.write(data)
                restored.append(rel)
            else:
                if os.path.isfile(full):
                    os.remove(full)
                    restored.append(rel + "（已删除）")
                else:
                    restored.append(rel + "（本就不存在）")
        except OSError as e:
            failed.append({"path": rel, "reason": str(e)})
    if safety_id:
        commit_batch(safety_id, workspace=ws, cfg=cfg, scope=scope)
    return {"ok": not failed, "restored": restored, "failed": failed,
            "safety_batch": safety_id, "scope": scope_id(scope)}
