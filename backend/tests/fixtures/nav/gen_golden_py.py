"""用 Python AST 为 fixtures/nav/python/*.py 生成权威 golden 标注。

golden 规则（docs/file-navigation-design.md §8）：命名函数（含 async）、类方法、
类；不含匿名函数、lambda、变量、import、type alias、属性声明。嵌套定义计入。
AST 是权威解析器，与行级提取器相互独立，避免自证循环。
"""

import ast
import json
import os
import sys


def collect(tree: ast.AST, in_class: bool = False) -> list[dict]:
    out: list[dict] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            kind = "method" if in_class else "function"
            out.append({"name": node.name, "kind": kind, "start_line": node.lineno})
            out.extend(collect(node, in_class=False))
        elif isinstance(node, ast.ClassDef):
            out.append({"name": node.name, "kind": "class", "start_line": node.lineno})
            out.extend(collect(node, in_class=True))
    return out


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    src_dir = os.path.join(here, "python")
    total = 0
    for name in sorted(os.listdir(src_dir)):
        if not name.endswith(".py"):
            continue
        path = os.path.join(src_dir, name)
        try:
            tree = ast.parse(open(path, encoding="utf-8").read())
        except SyntaxError as e:
            print(f"[skip] {name}: 语法错误 {e}")
            continue
        symbols = collect(tree)
        golden = {"file": name, "language": "python",
                  "symbols": sorted(symbols, key=lambda s: s["start_line"])}
        out_path = path + ".golden.json"
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(golden, f, ensure_ascii=False, indent=2)
        total += len(symbols)
        print(f"{name}: {len(symbols)} symbols")
    print(f"total {total}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
