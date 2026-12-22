#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""strip_comments.py — 删除源码注释（保留 docstring 与功能性注释，行号不变）。"""
import argparse
import io
import os
import re
import sys
import tokenize

PY_DIRS = ["backend", "scripts", "tests"]
FE_DIRS = ["src", "electron"]
FE_ROOT_FILES = ["vite.config.ts"]
EXCLUDE = re.compile(r"(__pycache__|\.venv|\.trash|node_modules|dist|\\data\\|\.git)")

PY_FUNC = re.compile(r"(type:\s*ignore|noqa|fmt\s*:|pylint\s*:|flake8\s*:|pragma\s*:|nosec|isort\s*:|mypy\s*:|pyright\s*:)", re.I)
PY_CODING = re.compile(r"-\*-?\s*coding\s*[:=]", re.I)
JS_FUNC_LINE = re.compile(r"(eslint-|@ts-|@flow|@jsx|@preserve|prettier-ignore|istanbul|tslint\s*:|@vitest-environment)", re.I)
JS_FUNC_BLOCK = re.compile(r"(@preserve|@license|@cc_on|eslint-|istanbul|tslint\s*:|@vitest-environment)", re.I)


def is_py_func(comment):
    body = comment.lstrip("#").strip()
    if body.startswith("!"):
        return True
    if PY_CODING.match(body):
        return True
    return bool(PY_FUNC.match(body))


def strip_py(text):
    lines = text.splitlines(keepends=True)
    cuts = {}
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type != tokenize.COMMENT:
                continue
            if is_py_func(tok.string):
                continue
            row, col = tok.start
            cuts.setdefault(row, col)
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return text
    kept = removed = 0
    for row, col in cuts.items():
        line = lines[row - 1]
        kept_len = len(line[col:].rstrip("\r\n"))
        if kept_len:
            removed += 1
            lines[row - 1] = line[:col] + line[col + kept_len:]
    return "".join(lines), removed


def is_js_line_func(body):
    return bool(JS_FUNC_LINE.match(body.strip()))


def is_js_block_func(comment):
    if comment.startswith("/*!"):
        return True
    body = comment[2:-2].strip()
    return bool(JS_FUNC_BLOCK.match(body))


def strip_js(text):
    out = list(text)
    i, n = 0, len(text)
    state = "N"
    tpl_stack = 0
    removed = 0
    while i < n:
        c = text[i]
        if state == "N":
            if c == "}" and tpl_stack > 0:
                tpl_stack -= 1
                state = "TPL"
                i += 1
                continue
            if c == "'":
                state = "SQ"
            elif c == '"':
                state = "DQ"
            elif c == "`":
                state = "TPL"
            elif c == "/" and i + 1 < n:
                nxt = text[i + 1]
                if nxt == "/" and (i == 0 or text[i - 1] != "\\"):
                    j = text.find("\n", i + 2)
                    if j == -1:
                        j = n
                    if not is_js_line_func(text[i + 2:j]):
                        removed += 1
                        for k in range(i, j):
                            out[k] = " "
                    i = j
                    continue
                if nxt == "*":
                    j = text.find("*/", i + 2)
                    if j == -1:
                        return text
                    j += 2
                    if not is_js_block_func(text[i:j]):
                        removed += 1
                        for k in range(i, j):
                            if out[k] != "\n":
                                out[k] = " "
                    i = j
                    continue
            i += 1
        elif state in ("SQ", "DQ"):
            if c == "\\" and i + 1 < n:
                i += 2
                continue
            if c == state[0]:
                state = "N"
            elif c == "\n":
                state = "N"
            i += 1
        elif state == "TPL":
            if c == "\\" and i + 1 < n:
                i += 2
                continue
            if c == "`":
                state = "N"
            elif text[i:i + 2] == "${":
                tpl_stack += 1
                state = "N"
            i += 1
    if state != "N" and state not in ("SQ", "DQ", "TPL"):
        return text
    return "".join(out), removed


def strip_css(text):
    out = list(text)
    i, n = 0, len(text)
    removed = 0
    while i < n:
        if text[i:i + 2] == "/*":
            if text[i:i + 3] == "/*!":
                i += 2
                continue
            j = text.find("*/", i + 2)
            if j == -1:
                return text
            j += 2
            removed += 1
            for k in range(i, j):
                if out[k] != "\n":
                    out[k] = " "
            i = j
        else:
            i += 1
    return "".join(out), removed


def collect():
    files = []
    for d in PY_DIRS:
        if not os.path.isdir(d):
            continue
        for root, dirs, names in os.walk(d):
            dirs[:] = [x for x in dirs if not EXCLUDE.search(os.path.join(root, x) + os.sep)]
            for name in names:
                if name.endswith(".py") and not EXCLUDE.search(os.path.join(root, name)):
                    files.append(("py", os.path.join(root, name)))
    for d in FE_DIRS:
        if not os.path.isdir(d):
            continue
        for root, dirs, names in os.walk(d):
            dirs[:] = [x for x in dirs if not EXCLUDE.search(os.path.join(root, x) + os.sep)]
            for name in names:
                low = name.lower()
                if low.endswith((".ts", ".tsx", ".js", ".mjs", ".cjs")):
                    files.append(("js", os.path.join(root, name)))
                elif low.endswith(".css"):
                    files.append(("css", os.path.join(root, name)))
    for f in FE_ROOT_FILES:
        if os.path.isfile(f):
            files.append(("js", f))
    return files


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes", action="store_true", help="写入修改（默认 dry-run）")
    ap.add_argument("--list", action="store_true", help="逐文件列出删除数量")
    args = ap.parse_args()

    files = collect()
    total_removed = 0
    changed = 0
    for kind, path in files:
        try:
            with open(path, "r", encoding="utf-8") as f:
                text = f.read()
        except (UnicodeDecodeError, OSError):
            print(f"[skip] {path} 读取失败")
            continue
        if kind == "py":
            new, removed = strip_py(text)
        elif kind == "js":
            new, removed = strip_js(text)
        else:
            new, removed = strip_css(text)
        if new == text:
            continue
        total_removed += removed
        changed += 1
        if args.list:
            print(f"[{kind}] {path}: 删除注释 {removed} 处")
        if args.yes:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(new)
    mode = "已写入" if args.yes else "dry-run（加 --yes 写入）"
    print(f"{mode}：{changed}/{len(files)} 个文件有注释删除，共 {total_removed} 处注释")


if __name__ == "__main__":
    main()
