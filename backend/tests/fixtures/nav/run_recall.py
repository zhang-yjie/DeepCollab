"""recall/precision 验收脚本（可独立运行）。

用法：python backend/tests/fixtures/nav/run_recall.py
统计口径（docs/file-navigation-design.md §8）：
- recall = 命中 golden 数 / golden 总数（按 name + start_line 严格匹配）
- precision = 命中数 / 提取器输出总数
- 门槛：recall >= 97% 硬门槛（不达标 → 触发该语言 tree-sitter 条件引入）；
  precision >= 90% 软门槛（不达标 → 记录并人工复核提取规则）。
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.abspath(os.path.join(ROOT, "..", "..", ".."))
if BACKEND not in sys.path:
    sys.path.insert(0, BACKEND)

from code_nav import extract_symbols, load_file_lines  # noqa: E402

LANGS = ["python", "typescript", "javascript", "go", "rust", "java"]
RECALL_HARD = 0.97
PRECISION_SOFT = 0.90


def main() -> int:
    rows = []
    for lang in LANGS:
        lang_dir = os.path.join(ROOT, lang)
        if not os.path.isdir(lang_dir):
            print(f"[skip] {lang}: 目录不存在")
            continue
        golden_total = hit_total = output_total = 0
        misses: list[str] = []
        for name in sorted(os.listdir(lang_dir)):
            if name.endswith(".golden.json"):
                continue
            gpath = os.path.join(lang_dir, name + ".golden.json")
            if not os.path.exists(gpath):
                print(f"[warn] {lang}/{name}: 缺 golden")
                continue
            golden = json.load(open(gpath, encoding="utf-8"))["symbols"]
            lines, _lang, err = load_file_lines(os.path.join(lang_dir, name), {})
            if err:
                print(f"[warn] {lang}/{name}: {err.get('code')}")
                continue
            output = extract_symbols(lines, _lang)
            gset = {(s["name"], s["start_line"]) for s in golden}
            oset = {(s["name"], s["range"][0]) for s in output}
            hit = gset & oset
            golden_total += len(gset)
            output_total += len(oset)
            hit_total += len(hit)
            for g in sorted(gset - oset):
                misses.append(f"  {lang}/{name}: golden 未命中 {g[0]}@{g[1]}")
            for o in sorted(oset - gset):
                misses.append(f"  {lang}/{name}: 提取器多余 {o[0]}@{o[1]}")
        recall = hit_total / golden_total if golden_total else 1.0
        precision = hit_total / output_total if output_total else 1.0
        rows.append((lang, golden_total, hit_total, output_total, recall, precision))
        flag = ""
        if recall < RECALL_HARD:
            flag = "  <-- recall 未达硬门槛 97%（触发 tree-sitter 条件引入）"
        elif precision < PRECISION_SOFT:
            flag = "  <-- precision 未达软门槛 90%"
        print(f"{lang:12s} golden={golden_total:4d} hit={hit_total:4d} "
              f"output={output_total:4d} recall={recall*100:6.2f}% "
              f"precision={precision*100:6.2f}%{flag}")
        if misses:
            print("  明细:")
            print("\n".join(misses))
    print()
    for lang, g, h, o, r, p in rows:
        verdict = "PASS" if r >= RECALL_HARD and p >= PRECISION_SOFT else "FAIL"
        print(f"{verdict} {lang}: recall={r*100:.2f}% precision={p*100:.2f}%")
    bad = [r for r in rows if r[4] < RECALL_HARD or r[5] < PRECISION_SOFT]
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
