#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""utf8_replace.py — Deep Collab 文件安全操作门禁（批量替换版）。

设计目标：杜绝四类事故（乱码 / 误替换 / 误删 / 误覆盖），校验不通过**拒绝操作**。

用法:
  python scripts/utf8_replace.py <file> --old <旧文本> --new <新文本> [--all] [--yes] [--force] [--skip-paircheck]
  python scripts/utf8_replace.py <file> --regex <正则> <替换串> [--all] [--yes] [--force] [--skip-paircheck]
  python scripts/utf8_replace.py <file> --verify          # 全量体检（UTF-8/配对/编码完整性）

校验门禁（fail-closed，任一不过即拒绝，已写入则自动回滚）:
  R1 乱码防护
    R1.1 前置：文件必须合法 UTF-8（非法直接拒绝，防二次破坏）
    R1.2 后置：写入后仍合法 UTF-8
    R1.3 后置：替换区外字节级不变（按替换后区间逐段对比；不等长替换按偏移对齐，不误报）
    R1.4 后置：代码文件注释 /* */ 与括号 { } ( ) [ ] 配对数量与替换前一致（防未闭合注释吞规则）；
          文件本身含未配对示例/文案等合法场景时用 --skip-paircheck 显式豁免
  R2 误替换防护
    R2.1 匹配次数：0 次拒绝；>1 次必须 --all（默认拒绝，防误伤多处）
    R2.2 默认 dry-run：先打印每个匹配位置（行号+上下文），--yes 才真正写入
    R2.3 非匹配区不变：替换仅允许发生在匹配处，其他字节必须原样（逐处校验）
    R2.4 比例警戒：改动行数 ≥10 且 > 总行数 30% 时要求 --all 且 --yes 双确认（小文件/单行文件不误伤）
  R4 覆盖防护
    R4.1 写前自动备份 <file>.<时间戳>.bak（已存在则复用）
    R4.2 git 跟踪文件工作区已有未提交改动时：打印警告并要求 --force（防覆盖丢改动）
    R4.3 后置校验失败 → 自动回滚备份文件，报告错误
"""
import argparse
import bisect
import io
import itertools
import os
import re
import subprocess
import sys
import time


for _s in (sys.stdout, sys.stderr):
    if _s and hasattr(_s, 'reconfigure'):
        try:
            _s.reconfigure(encoding='utf-8', errors='replace')
        except Exception:
            pass


CODE_EXT = ('.ts', '.tsx', '.js', '.jsx', '.py', '.css', '.json', '.md', '.html', '.cjs')


def fail(msg, code=1):
    print(f'[拒绝] {msg}')
    sys.exit(code)


def read_bytes(path):
    if not os.path.isfile(path):
        fail(f'{path} 不存在或不是文件')
    with open(path, 'rb') as f:
        return f.read()


def read_utf8(path):
    raw = read_bytes(path)
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError as e:
        fail(f'{path} 不是合法 UTF-8（偏移 {e.start}）——拒绝操作，防止二次破坏')


def check_pairs(text, path):
    """R1.4：注释与括号配对计数。返回 (ok, 报告)。"""
    ext = os.path.splitext(path)[1].lower()
    if ext not in CODE_EXT:
        return True, '非代码文件，跳过配对检查'
    report = []
    for a, b, name in (('/*', '*/', '注释'), ('{', '}', '花括号'), ('(', ')', '圆括号'), ('[', ']', '方括号')):
        ca, cb = text.count(a), text.count(b)
        ok = ca == cb
        report.append(f'{name} {a}{b}: {ca}/{cb} {"✓" if ok else "✗ 不配对"}')
        if not ok:
            return False, '; '.join(report)
    return True, '; '.join(report)


def check_utf8(raw, path):
    try:
        raw.decode('utf-8')
        return True
    except UnicodeDecodeError:
        return False


def git_dirty(path):
    """R4.2：文件被 git 跟踪且有未提交改动？（untracked 新文件不算 dirty）"""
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


def backup(path):
    """R4.1：写前备份。返回备份路径。"""
    ts = time.strftime('%Y%m%d-%H%M%S')
    bak = f'{path}.{ts}.bak'
    n = 1
    while os.path.exists(bak):
        bak = f'{path}.{ts}-{n}.bak'
        n += 1
    with open(path, 'rb') as f:
        data = f.read()
    with open(bak, 'wb') as f:
        f.write(data)
    return bak


def collect_matches(text, old=None, regex=None):
    """返回 [(start, end, 行号, 行内容)]。

    性能：预构建换行位置索引 + 一次 split，行号 O(log n) 二分查找——
    整体 O(n + m·log n)，避免每个匹配都全文件扫描（旧实现 O(m·n)，
    1MB/5000 处匹配实测 88s）。
    """
    out = []
    nl = [m.start() for m in re.finditer('\n', text)]
    lines = text.split('\n')

    def line_of(pos):
        return bisect.bisect_right(nl, pos) + 1

    if old is not None:
        if old == '':
            fail('old 文本不能为空字符串（会无限匹配）')
        pos = 0
        while True:
            i = text.find(old, pos)
            if i == -1:
                break
            ln = line_of(i)
            out.append((i, i + len(old), ln, lines[ln - 1]))
            pos = i + len(old)
    else:
        for m in re.finditer(regex, text):
            ln = line_of(m.start())
            out.append((m.start(), m.end(), ln, lines[ln - 1]))
    return out


def apply_replace(text, matches, new_part):
    """执行替换，返回 (text_new, new_spans)。

    new_spans[i] = (s, e) 为第 i 处替换后在 text_new 中的区间（新坐标），
    供 R1.3 校验对齐非匹配区（不等长替换时旧坐标会偏移，必须用新坐标）。
    """
    buf = []
    spans = []
    cur = 0
    pos = 0
    for s, e, *_ in matches:
        buf.append(text[pos:s])
        cur += s - pos
        buf.append(new_part)
        spans.append((cur, cur + len(new_part)))
        cur += len(new_part)
        pos = e
    buf.append(text[pos:])
    return ''.join(buf), spans


def verify_after(text_old, text_new, path, old_spans, new_spans, skip_paircheck=False):
    """后置校验：任一不过返回错误信息，None 表示全部通过。"""
    
    if len(old_spans) != len(new_spans):
        return 'R1.3 内部错误：匹配区间记录不一致'
    po = pn = 0
    for (so, eo, *_), (sn, en) in zip(old_spans, new_spans):
        if text_old[po:so] != text_new[pn:sn]:
            return 'R1.3 匹配区之外的内容发生了变化——可能误替换，拒绝'
        po, pn = eo, en
    if text_old[po:] != text_new[pn:]:
        return 'R1.3 匹配区之外的内容发生了变化——可能误替换，拒绝'
    
    if not skip_paircheck:
        ok, rep = check_pairs(text_new, path)
        if not ok:
            return f'R1.4 配对校验失败：{rep}'
    return None


def main():
    ap = argparse.ArgumentParser(description='Deep Collab 安全批量替换（四重门禁）')
    ap.add_argument('file')
    ap.add_argument('--old', help='字面替换：旧文本')
    ap.add_argument('--new', default='', help='字面替换：新文本')
    ap.add_argument('--regex', nargs=2, metavar=('PATTERN', 'REPL'), help='正则替换')
    ap.add_argument('--all', action='store_true', help='允许 0..N 次替换（默认必须恰好 1 次）')
    ap.add_argument('--yes', action='store_true', help='跳过 dry-run 预览，直接执行')
    ap.add_argument('--force', action='store_true', help='R4.2：确认覆盖 git 未提交改动的工作区文件')
    ap.add_argument('--skip-paircheck', action='store_true', help='R1.4：显式豁免配对校验（文件本身含未配对示例/文案等合法场景）')
    ap.add_argument('--verify', action='store_true', help='仅全量体检，不写文件')
    args = ap.parse_args()

    path = args.file
    text_old = read_utf8(path)

    if args.verify:
        ok, rep = check_pairs(text_old, path)
        print(f'[ok] UTF-8 合法；{rep}')
        return

    
    if args.old is not None:
        matches = collect_matches(text_old, old=args.old)
    elif args.regex:
        try:
            re.compile(args.regex[0])
        except re.error as e:
            fail(f'正则错误: {e}')
        matches = collect_matches(text_old, regex=args.regex[0])
    else:
        fail('需提供 --old/--new 或 --regex')

    
    if len(matches) == 0:
        fail(f'未找到匹配（0 次）——可能拼写错误或已替换过')
    if len(matches) > 1 and not args.all:
        fail(f'匹配 {len(matches)} 次（>1），需 --all 才允许批量替换（R2.1）')

    
    print(f'文件: {path}（{len(text_old.splitlines())} 行）')
    print(f'匹配 {len(matches)} 处:')
    for s, e, ln, line in matches[:20]:
        ctx = line.strip()[:80]
        print(f'  L{ln}: {ctx}')
    if len(matches) > 20:
        print(f'  …其余 {len(matches) - 20} 处省略')
    if not args.yes:
        print('[dry-run] 未写入。确认无误后加 --yes 执行。')
        return

    
    new_part = args.new if args.old is not None else args.regex[1]
    text_new, new_spans = apply_replace(text_old, matches, new_part)

    if text_new == text_old:
        fail('替换结果无变化（可能正则写错），未写入')

    
    total = len(text_old.splitlines())
    changed = sum(1 for a, b in itertools.zip_longest(text_old.splitlines(), text_new.splitlines(), fillvalue='') if a != b)
    if changed >= 10 and changed > total * 0.3 and not (args.all and args.yes):
        fail(f'改动行 {changed}/{total}（≥10 行且 >30%），需 --all --yes 双确认（R2.4）')

    
    dirty = git_dirty(path)
    if dirty and not args.force:
        fail(f'R4.2 {path} 在 git 中有未提交改动，覆盖会丢失它们——确认则加 --force')

    
    bak = backup(path)

    
    raw_new = text_new.encode('utf-8')
    tmp_path = f'{path}.{os.getpid()}.tmp'
    with open(tmp_path, 'wb') as f:
        f.write(raw_new)
    os.replace(tmp_path, path)

    
    if read_bytes(path) != raw_new:
        err = 'R1.2 磁盘内容与预期不一致（写入不完整）'
    else:
        err = verify_after(text_old, text_new, path, matches, new_spans, skip_paircheck=args.skip_paircheck)
    if err:
        rollback_tmp = f'{path}.{os.getpid()}.rollback.tmp'
        with open(rollback_tmp, 'wb') as f:
            f.write(read_bytes(bak))
        os.replace(rollback_tmp, path)
        fail(f'{err}——已自动回滚到备份 {os.path.basename(bak)}')

    print(f'[ok] 替换 {len(matches)} 处并写入；备份: {os.path.basename(bak)}')


if __name__ == '__main__':
    main()
