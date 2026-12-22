# -*- coding: utf-8 -*-
"""check_key_leak.py — 日志/trace 路径的 API key 明文泄漏检查（第一批测试计划 #6，C16/P2）。

扫描后端运行时产物（data 目录）中是否出现真实 API key 明文：
- `sk-` 前缀密钥串（长度阈值默认 16，可 --min-len 覆盖）
- JSON `"api_key": "<明文>"` 字段（非掩码）

豁免（合法存储）：
- config.json / config.json.bak（key 的合法落盘位置）
- .git / node_modules / dist / tests / src（源码与测试夹具，不是运行时产物）

用法：
    python scripts/check_key_leak.py            # 扫描 data 目录（默认 backend/data）
    python scripts/check_key_leak.py -p <dir>   # 指定目录
    python scripts/check_key_leak.py --min-len 20

退出码：0 = 无泄漏；1 = 检出泄漏；2 = 用法/IO 错误。
"""
import argparse
import os
import re
import sqlite3
import sys

API_KEY_FIELD_RE = re.compile(rb'"api_key"\s*:\s*"(?!\*{2,})[^"]{8,}"')  


SKIP_DIRS = {".git", "node_modules", "dist", "__pycache__", ".pytest_cache"}
SKIP_FILES = {"config.json", "config.json.bak", "config.json.tmp"}

DATA_SKIP_PREFIXES = ("config.json",)


def iter_scan_files(root: str):
    """遍历 root 下应扫描的文件（跳过豁免）。"""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for fn in filenames:
            if fn in SKIP_FILES or fn.startswith(DATA_SKIP_PREFIXES):
                continue
            yield os.path.join(dirpath, fn)


def scan_bytes(data: bytes, min_len: int = 16) -> list[tuple[str, int]]:
    """在字节内容中找 key 模式。返回 [(模式, 位置)]。"""
    pat = re.compile(rb"sk-[A-Za-z0-9_\-]{%d,}" % (min_len - 3))
    hits = [(m.group(0).decode("ascii", "replace"), m.start()) for m in pat.finditer(data)]
    hits += [(m.group(0).decode("ascii", "replace"), m.start()) for m in API_KEY_FIELD_RE.finditer(data)]
    return hits


def scan_file(path: str, min_len: int = 16) -> list[tuple[str, int]]:
    """扫描单个文件（文本/SQLite/二进制通用）。"""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        print(f"[warn] 无法读取 {path}: {e}", file=sys.stderr)
        return []
    if not data:
        return []
    
    return scan_bytes(data, min_len)


def check_root(root: str, min_len: int = 16) -> list[str]:
    """扫描目录，返回命中描述列表（含文件与位置）。"""
    findings = []
    if not os.path.isdir(root):
        
        print(f"[warn] 目录不存在，跳过扫描: {root}", file=sys.stderr)
        return findings
    for path in iter_scan_files(root):
        for pat, pos in scan_file(path, min_len):
            
            snippet = ""
            try:
                with open(path, "rb") as f:
                    f.seek(max(0, pos - 60))
                    snippet = f.read(160).decode("utf-8", "replace").replace("\n", " ")
            except OSError:
                pass
            findings.append(f"{path}: 命中 {pat!r} (offset={pos}) …{snippet}")
    return findings


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="扫描日志/trace 路径的 API key 明文泄漏")
    ap.add_argument("-p", "--path", default=None, help="扫描目录（默认 data 目录）")
    ap.add_argument("--min-len", type=int, default=16, help="sk- 密钥最短长度（默认 16）")
    args = ap.parse_args(argv)

    if args.path:
        root = args.path
    else:
        
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        root = os.path.join(repo_root, "backend", "data")

    findings = check_root(root, args.min_len)
    if findings:
        print(f"[FAIL] 检出 {len(findings)} 处 API key 明文泄漏（{root}）:")
        for f in findings:
            print("  - " + f)
        print("豁免说明: config.json/config.json.bak 为 key 合法存储，不在此列。")
        return 1
    print(f"[OK] {root}: 未检出 API key 明文泄漏（阈值 sk-≥{args.min_len}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
