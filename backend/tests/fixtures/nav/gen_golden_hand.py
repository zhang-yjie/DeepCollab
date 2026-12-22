"""为 fixtures/nav/{go,rust,java,javascript}/* 生成 golden 标注（人工标注硬编码）。

golden 规则（docs/file-navigation-design.md §8）：命名函数（含 async）、类方法、
类、struct、interface、enum、trait；含嵌套定义；不含匿名函数、lambda、变量、
import、type alias、属性声明。
"""

import json
import os


GO = {
    "basic.go": [("New", "function", 3), ("Counter", "struct", 7),
                 ("Add", "method", 11), ("Value", "method", 15)],
    "methods.go": [("Rect", "struct", 3), ("Area", "method", 7),
                   ("Scale", "method", 11), ("Perimeter", "method", 16)],
    "struct_iface.go": [("KVStore", "interface", 3), ("memoryStore", "struct", 8),
                        ("NewMemoryStore", "function", 12), ("Get", "method", 16),
                        ("Set", "method", 21)],
    "closures.go": [("MakeAdder", "function", 3), ("MakeCounter", "function", 9)],
    "strings.go": [("Quote", "function", 3), ("Raw", "function", 7),
                   ("BraceCount", "function", 11)],
    "comments.go": [("Trim", "function", 4)],
    "one_liners.go": [("Noop", "function", 3), ("Max", "function", 5),
                      ("Empty", "struct", 7), ("Point", "struct", 9),
                      ("Sum", "method", 13)],
    "generics.go": [("Map", "function", 3), ("Pair", "struct", 11)],
    "main_pkg.go": [("main", "function", 5), ("helper", "function", 9)],
    "mixed.go": [("Repo", "struct", 7), ("NewRepo", "function", 11),
                 ("Save", "method", 15), ("Load", "method", 23)],
}

RUST = {
    "basic.rs": [("Counter", "struct", 1), ("new", "method", 6),
                 ("increment", "method", 10), ("value", "method", 14)],
    "structs_enums.rs": [("Status", "enum", 1), ("Point", "struct", 7),
                         ("Labeled", "struct", 12)],
    "trait_impl.rs": [("Speaker", "trait", 1), ("Dog", "struct", 6),
                      ("speak", "method", 11), ("name", "method", 15)],
    "strings.rs": [("brace_count", "function", 1), ("quoted", "function", 5),
                   ("raw_string", "function", 9)],
    "comments.rs": [("trim", "function", 4), ("contains_brace", "function", 13)],
    "nested.rs": [("outer", "function", 1), ("inner", "function", 2),
                  ("Calc", "struct", 8), ("build", "method", 11),
                  ("helper", "function", 12)],
    "async_fn.rs": [("fetch", "function", 1), ("Client", "struct", 6),
                    ("get", "method", 11), ("http_get", "function", 16)],
    "one_liners.rs": [("noop", "function", 1), ("add", "function", 3),
                      ("Empty", "struct", 5), ("Single", "struct", 7),
                      ("double", "method", 12)],
    "generics.rs": [("first", "function", 1), ("Wrapper", "struct", 5),
                    ("get", "method", 10)],
    "mixed.rs": [("Registry", "struct", 3), ("new", "method", 8),
                 ("insert", "method", 12), ("lookup", "method", 16),
                 ("total", "function", 21)],
}

JAVA = {
    "basic.java": [("Calculator", "class", 3), ("Calculator", "method", 6),
                   ("add", "method", 10), ("getTotal", "method", 15)],
    "modifiers.java": [("Utils", "class", 3), ("join", "method", 6),
                       ("log", "method", 15)],
    "interface_repo.java": [("Repository", "interface", 3), ("save", "method", 6)],
    "enum_color.java": [("Color", "enum", 3), ("hex", "method", 8)],
    "strings_braces.java": [("Formatter", "class", 3), ("wrap", "method", 4),
                            ("json", "method", 8), ("multi", "method", 12)],
    "comments.java": [("Commented", "class", 3), ("braceCount", "method", 5)],
    "nested.java": [("Outer", "class", 3), ("Inner", "class", 6),
                    ("bump", "method", 7), ("Nested", "class", 13),
                    ("tag", "method", 14)],
    "one_liners.java": [("Tiny", "class", 3), ("noop", "method", 4),
                        ("square", "method", 6), ("isZero", "method", 8)],
    "generics.java": [("Collections", "class", 5), ("first", "method", 6),
                      ("of", "method", 10), ("Pair", "class", 14),
                      ("Pair", "method", 18)],
    "abstract_class.java": [("Shape", "class", 3), ("describe", "method", 6),
                            ("Circle", "class", 11), ("Circle", "method", 14),
                            ("area", "method", 19)],
    "mixed.java": [("App", "class", 3), ("main", "method", 6),
                   ("run", "method", 11), ("version", "method", 18),
                   ("Logger", "class", 24), ("info", "method", 25)],
}

JS = {
    "basic.js": [("greet", "function", 2), ("Counter", "class", 6),
                 ("constructor", "method", 7), ("increment", "method", 11),
                 ("double", "function", 17)],
    "strings_braces.js": [("parseTemplate", "function", 2),
                          ("regexLike", "function", 9), ("Escaper", "class", 14),
                          ("escape", "method", 15)],
    "comments.js": [("strip", "function", 3), ("Parser", "class", 8),
                    ("parse", "method", 10)],
    "nested.js": [("outer", "function", 2), ("inner", "function", 3),
                  ("Wrapper", "class", 9), ("build", "method", 10),
                  ("helper", "function", 11)],
    "one_liners.js": [("noop", "function", 2), ("add", "function", 3),
                      ("Empty", "class", 4), ("Single", "class", 5),
                      ("getValue", "method", 6)],
    "async_fn.js": [("load", "function", 2), ("run", "function", 7),
                    ("Service", "class", 11), ("query", "method", 12)],
    "object_methods.js": [("request", "function", 11)],
    "arrow_vars.js": [("inc", "function", 2), ("noop", "function", 3),
                      ("pick", "function", 4), ("counter", "function", 5),
                      ("use", "function", 7)],
    "generator.js": [("range", "function", 2), ("Stream", "class", 8),
                     ("values", "method", 9)],
    "mixed.js": [("main", "function", 4), ("Store", "class", 10),
                 ("add", "method", 13), ("value", "method", 17)],
}


def _write(here: str, lang: str, data: dict) -> int:
    src_dir = os.path.join(here, lang)
    total = 0
    for name, symbols in sorted(data.items()):
        path = os.path.join(src_dir, name)
        if not os.path.exists(path):
            print(f"[missing] {lang}/{name}")
            continue
        items = [{"name": n, "kind": k, "start_line": s} for n, k, s in symbols]
        golden = {"file": name, "language": lang,
                  "symbols": sorted(items, key=lambda x: x["start_line"])}
        with open(path + ".golden.json", "w", encoding="utf-8") as f:
            json.dump(golden, f, ensure_ascii=False, indent=2)
        total += len(items)
        print(f"{lang}/{name}: {len(items)} symbols")
    return total


def main() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    t = 0
    t += _write(here, "go", GO)
    t += _write(here, "rust", RUST)
    t += _write(here, "java", JAVA)
    t += _write(here, "javascript", JS)
    print(f"total {t}")


if __name__ == "__main__":
    main()
