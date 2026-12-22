"""skill 体积统计（§8.4：目标 300-500 token，口径与 _estimate_tokens 一致）。

用法：python scripts/skill_size_check.py [--verbose]
退出码：0 = 全部 ≤500 token；1 = 存在超限。
"""
import os
import re
import sys

PROMPTS_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backend", "prompts", "skills")
MAX_TOKENS = 500
MIN_TOKENS = 100  


def estimate_tokens(text: str) -> int:
    
    cn = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    en = len(text) - cn
    return int((cn * 1.0 + en / 4.0 + 1) * 1.8)


def main() -> int:
    verbose = "--verbose" in sys.argv
    rows = []
    for fname in sorted(os.listdir(PROMPTS_DIR)):
        if not fname.endswith(".md"):
            continue
        path = os.path.join(PROMPTS_DIR, fname)
        text = open(path, encoding="utf-8").read()
        fm = re.match(r"^---\s*\n.*?\n---\s*\n", text, re.S)
        body = text[fm.end():] if fm else text
        est = estimate_tokens(body)
        rows.append((fname, len(body), est))
        if verbose or est > MAX_TOKENS or est < MIN_TOKENS:
            flag = "OVER" if est > MAX_TOKENS else ("thin" if est < MIN_TOKENS else "ok")
            print(f"{fname:32s} body={len(body):5d}ch  est={est:4d} tok  {flag}")
    over = [r for r in rows if r[2] > MAX_TOKENS]
    print(f"\n共 {len(rows)} 个 skill，超限 {len(over)} 个")
    if not verbose and not over:
        print("全部在 500 token 目标区间内（§8.4）")
    return 1 if over else 0


if __name__ == "__main__":
    sys.exit(main())
