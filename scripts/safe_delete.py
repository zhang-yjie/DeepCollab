#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""safe_delete.py — Deep Collab 文件安全操作门禁（删除版）。

设计目标：杜绝「错误删除文件」（R3）。
- 删除前强制备份到 <文件所在目录>/.trash/（时间戳命名，可恢复）
- git 跟踪且工作区有未提交改动 → 默认拒绝（--force 才允许，防误删丢改动）
- 删除后校验：目标确实已删除、备份确实已生成
- 任一校验不过 → 拒绝，不执行删除

用法:
  python scripts/safe_delete.py <file> [<file> ...] [--force]
"""
import argparse
import os
import shutil
import subprocess
import sys
import time


def fail(msg):
    print(f'[拒绝] {msg}')
    sys.exit(1)


def git_dirty(path):
    """R3.1：文件被 git 跟踪且有未提交改动？（untracked 新文件不算 dirty）"""
    try:
        d = os.path.dirname(os.path.abspath(path))
        r = subprocess.run(['git', '-C', d, 'status', '--porcelain', '--', path],
                           capture_output=True, text=True, timeout=10)
        for line in r.stdout.splitlines():
            if not line.startswith('??'):
                return True
        return False
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser(description='Deep Collab 安全删除（备份 + git 校验）')
    ap.add_argument('files', nargs='+')
    ap.add_argument('--force', action='store_true', help='确认删除 git 有未提交改动的文件')
    args = ap.parse_args()

    for path in args.files:
        if not os.path.isfile(path):
            fail(f'{path} 不存在或不是文件——拒绝')

        
        if git_dirty(path) and not args.force:
            fail(f'R3.1 {path} 在 git 中有未提交改动，删除会丢失它们——确认则加 --force')

        
        trash_dir = os.path.join(os.path.dirname(os.path.abspath(path)) or '.', '.trash')
        os.makedirs(trash_dir, exist_ok=True)
        ts = time.strftime('%Y%m%d-%H%M%S')
        base = os.path.basename(path)
        bak = os.path.join(trash_dir, f'{base}.{ts}')
        n = 1
        while os.path.exists(bak):
            bak = os.path.join(trash_dir, f'{base}.{ts}-{n}')
            n += 1
        shutil.copy2(path, bak)

        
        os.remove(path)

        
        if os.path.exists(path):
            fail(f'{path} 删除后仍存在——异常，拒绝')
        if not os.path.isfile(bak):
            fail(f'{path} 已删除但备份缺失（{bak}）——异常')

        print(f'[ok] 已删除 {path}')
        print(f'     备份: {bak}（可 Copy-Item 恢复）')


if __name__ == '__main__':
    main()
