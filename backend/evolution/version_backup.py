"""迭代 21（详细设计 16 §5）：后端源码进化——git tag 版本管理 + 回滚 + 极简描述。

设计原则（§5）：
- 每次进化测试通过 + 健康检查通过 → git tag evolve-good-{N} 标记已知良好版本
- 保留最近 5 个版本，超过自动清理
- 回滚 = git checkout 到指定 known-good tag
- 版本索引文件 evolve_versions.json 为辅助展示（git tag 是唯一真源）
- 极简摘要 ≤16 中文字符（或 ≤40 ASCII 字符），用于版本列表 UI

函数签名：
- mark_good_tag(summary, label, files) → str：打标记
- rollback_to_tag(tag=None) → str：回滚
- list_good_tags(limit=10) → list[str]：列出已知良好版本
- get_version_index() → dict：读取版本索引
- get_current_good_tag() → str | None：当前 HEAD 对应的 known-good tag
"""

import json
import logging
import os
import re
import subprocess
import time
from typing import Optional

logger = logging.getLogger(__name__)


TAG_PREFIX = "evolve-good-"
MAX_KEEP_VERSIONS = 5
MAX_LABEL_CHARS = 16  
MAX_LABEL_ASCII = 40  
_VERSIONS_INDEX_FILE = "evolve_versions.json"


def _project_root() -> str:
    """项目根目录绝对路径。"""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _data_dir() -> str:
    """data 目录路径（优先 SUPERGUY_DATA_DIR 环境变量，否则项目根/backend/data）。"""
    env = os.environ.get("SUPERGUY_DATA_DIR")
    if env:
        return env
    return os.path.join(_project_root(), "backend", "data")


def _versions_path() -> str:
    return os.path.join(_data_dir(), _VERSIONS_INDEX_FILE)


def _run_git(args: list[str], cwd: str | None = None) -> subprocess.CompletedProcess:
    """执行 git 命令，统一异常包装。"""
    if cwd is None:
        cwd = _project_root()
    return subprocess.run(
        ["git"] + args,
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def _validate_label(label: str) -> None:
    """校验极简摘要长度（≤16 中文字符 或 ≤40 ASCII 字符，非空，单行）。"""
    if not label or not label.strip():
        raise ValueError("label 不能为空")
    label = label.strip()
    if "\n" in label:
        raise ValueError("label 必须为单行")
    
    char_count = 0
    ascii_count = 0
    for ch in label:
        if ord(ch) > 127:
            char_count += 1
        else:
            ascii_count += 1
    if char_count > 0 and char_count > MAX_LABEL_CHARS:
        raise ValueError(f"label 中文字符数 {char_count} > {MAX_LABEL_CHARS}")
    if char_count == 0 and ascii_count > MAX_LABEL_ASCII:
        raise ValueError(f"label ASCII 字符数 {ascii_count} > {MAX_LABEL_ASCII}")


def list_good_tags(limit: int = 10) -> list[str]:
    """列出最近 N 个已知良好版本标签（新→旧）。"""
    result = _run_git(["tag", "-l", f"{TAG_PREFIX}*", "--sort=-creatordate"])
    tags = [t.strip() for t in (result.stdout or "").split("\n") if t.strip()]
    return tags[:limit]


def _parse_max_n(tags: list[str]) -> int:
    """从标签列表中提取最大 N 值。"""
    max_n = 0
    for t in tags:
        m = re.match(rf"^{re.escape(TAG_PREFIX)}(\d+)$", t)
        if m:
            n = int(m.group(1))
            if n > max_n:
                max_n = n
    return max_n


def _cleanup_old_tags(max_keep: int = MAX_KEEP_VERSIONS) -> None:
    """清理超过 max_keep 的旧标签（本地删除，不推远程）。"""
    tags = list_good_tags(limit=999)
    for old_tag in tags[max_keep:]:
        try:
            _run_git(["tag", "-d", old_tag])
            logger.info("evolution: 清理旧 tag %s", old_tag)
        except Exception as e:
            logger.warning("evolution: 清理旧 tag %s 失败: %s", old_tag, e)


def _update_version_index(tag: str, summary: str, label: str, files: list[str]) -> None:
    """更新版本索引文件 evolve_versions.json（辅助展示，git tag 是唯一真源）。"""
    p = _versions_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)

    data = {}
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        pass

    if not isinstance(data, dict):
        data = {}

    versions = data.get("versions", [])
    if not isinstance(versions, list):
        versions = []

    
    existing = None
    for v in versions:
        if isinstance(v, dict) and v.get("tag") == tag:
            existing = v
            break
    if existing:
        existing["summary"] = summary
        existing["label"] = label
        existing["files_changed"] = files
        existing["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    else:
        versions.insert(0, {
            "tag": tag,
            "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "summary": summary,
            "label": label,
            "files_changed": files,
        })

    
    versions = versions[: MAX_KEEP_VERSIONS * 2]

    data["current_tag"] = tag
    data["max_versions"] = MAX_KEEP_VERSIONS
    data["versions"] = versions

    tmp = f"{p}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def mark_good_tag(summary: str, label: str, files: list[str]) -> str:
    """进化成功后打 tag 标记已知良好版本。

    Args:
        summary: 完整描述（存 evolve_versions.json）
        label: 极简摘要 ≤16 中文字符（存 git tag message + 回滚列表展示）
        files: 本次改动的文件列表

    Returns:
        标签名，如 "evolve-good-15"
    """
    _validate_label(label)

    tags = list_good_tags()
    next_n = _parse_max_n(tags) + 1
    tag = f"{TAG_PREFIX}{next_n}"

    
    result = _run_git(["tag", tag, "-m", label])
    if result.returncode != 0:
        raise RuntimeError(f"git tag 失败: {result.stderr.strip()}")

    
    _cleanup_old_tags(MAX_KEEP_VERSIONS)

    
    _update_version_index(tag, summary, label, files)

    logger.info("evolution: 已标记已知良好版本 %s — %s", tag, label)
    return tag


def rollback_to_tag(tag: str | None = None) -> str:
    """回滚到指定 known-good tag（默认回滚到最新前一个版本）。

    Args:
        tag: 目标 tag 名，None 则自动选最新前一个

    Returns:
        实际回滚到的 tag 名
    """
    tags = list_good_tags()
    if not tags:
        raise RuntimeError("无已知良好版本可回滚")

    if tag is None:
        if len(tags) < 2:
            raise RuntimeError(f"仅 1 个已知良好版本（{tags[0]}），无更早版本可回滚")
        tag = tags[1]  

    if tag not in tags:
        
        result = _run_git(["tag", "-l", tag])
        if tag not in (result.stdout or "").strip().split("\n"):
            raise RuntimeError(f"标签不存在: {tag}")

    result = _run_git(["checkout", tag])
    if result.returncode != 0:
        raise RuntimeError(f"git checkout 失败: {result.stderr.strip()}")

    logger.info("evolution: 已回滚到 %s", tag)
    return tag


def get_current_good_tag() -> str | None:
    """获取当前 HEAD 对应的 known-good tag（如果有）。"""
    tags = list_good_tags()
    for tag in tags:
        
        result = _run_git(["rev-parse", tag])
        tag_sha = (result.stdout or "").strip()
        if not tag_sha:
            continue
        result = _run_git(["rev-parse", "HEAD"])
        head_sha = (result.stdout or "").strip()
        if tag_sha == head_sha:
            return tag
    return None


def get_version_index() -> dict:
    """读取版本索引文件（辅助展示）。"""
    p = _versions_path()
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"current_tag": None, "max_versions": MAX_KEEP_VERSIONS, "versions": []}


def stash_push(label: str = "") -> str | None:
    """进化前暂存未提交改动。返回 stash 引用名（如 "stash@{0}"），无改动则返回 None。"""
    msg = f"pre-evolve-{label}" if label else "pre-evolve"
    
    result = _run_git(["diff", "--quiet"])
    if result.returncode == 0:
        
        result2 = _run_git(["diff", "--cached", "--quiet"])
        if result2.returncode == 0:
            return None  

    result = _run_git(["stash", "push", "-m", msg])
    if result.returncode != 0:
        raise RuntimeError(f"git stash 失败: {result.stderr.strip()}")
    logger.info("evolution: git stash push -m '%s'", msg)
    return msg


def stash_pop() -> None:
    """恢复最近一次进化 stash。"""
    
    result = _run_git(["stash", "list"])
    lines = (result.stdout or "").strip().split("\n")
    for line in lines:
        if "pre-evolve" in line:
            
            m = re.match(r"(stash@\{\d+\})", line)
            if m:
                ref = m.group(1)
                _run_git(["stash", "pop", ref])
                logger.info("evolution: git stash pop %s", ref)
                return
    logger.warning("evolution: 未找到 pre-evolve stash，跳过 pop")


def stash_drop() -> None:
    """丢弃最近一次进化 stash（进化成功后调用）。"""
    result = _run_git(["stash", "list"])
    lines = (result.stdout or "").strip().split("\n")
    for line in lines:
        if "pre-evolve" in line:
            m = re.match(r"(stash@\{\d+\})", line)
            if m:
                ref = m.group(1)
                _run_git(["stash", "drop", ref])
                logger.info("evolution: git stash drop %s", ref)
                return


def commit_all_changes(label: str) -> tuple[bool, list[str]]:
    """一键重启发布：提交工作区全部改动（含未跟踪文件）。

    自动身份（不依赖全局 git config）；无改动则跳过提交。
    Args:
        label: 发布摘要（进入 commit message）
    Returns:
        (是否有提交, 本次变更文件列表)
    """
    status = _run_git(["status", "--porcelain"])
    if not (status.stdout or "").strip():
        return False, []
    add = _run_git(["add", "-A"])
    if add.returncode != 0:
        raise RuntimeError(f"git add 失败: {add.stderr.strip()}")
    commit = _run_git([
        "-c", "user.name=DeepCollab",
        "-c", "user.email=deepcollab@local",
        "commit", "-m", f"release: {label}",
    ])
    if commit.returncode != 0:
        raise RuntimeError(f"git commit 失败: {commit.stderr.strip()}")
    show = _run_git(["show", "--name-only", "--format=", "HEAD"])
    files = [l.strip() for l in (show.stdout or "").splitlines() if l.strip()]
    logger.info("evolution: 发布提交完成，%d 个文件", len(files))
    return True, files


def restore_to_tag(tag: str) -> None:
    """一键重启恢复：暂存未提交改动（git stash list 可找回）→ checkout 到目标版本。"""
    stash = _run_git(["stash", "push", "--include-untracked", "-m", "pre-restore"])
    if stash.returncode != 0 and stash.returncode != 1:
        raise RuntimeError(f"git stash 失败: {stash.stderr.strip()}")
    checkout = _run_git(["checkout", tag])
    if checkout.returncode != 0:
        raise RuntimeError(f"git checkout 失败: {checkout.stderr.strip()}")
    logger.info("evolution: 已恢复发布版本 %s", tag)
