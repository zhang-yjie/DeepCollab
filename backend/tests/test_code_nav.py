"""backend/tests/test_code_nav.py — 文件导航工具测试（docs/file-navigation-design.md §11）。

覆盖：四操作契约、预算（单次截断/累计耗尽/索引免费/reset）、6 语言提取器、
安全（区外拒绝/二进制/超限/缓存损坏）、真值集 recall 验收。
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend import code_nav  # noqa: E402
from backend.core.context import config_var, reset_turn_state, workspace_var  # noqa: E402
from backend.tools.code_nav_tools import (  # noqa: E402
    OutlineTool,
    ProjectIndexTool,
    ReadLinesTool,
    SymbolDetailTool,
)

NAV_CFG = {
    "nav": {
        "budget": {"single_tokens": 8000, "cumulative_ratio": 0.5},
        "extractor": {"max_chars": 200000, "max_symbols": 5000},
    }
}


@pytest.fixture
def ws(tmp_path):
    workspace_var.set(str(tmp_path))
    config_var.set(json.loads(json.dumps(NAV_CFG)))
    reset_turn_state()
    yield tmp_path
    workspace_var.set(None)
    config_var.set(None)


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _err_code(result) -> str:
    return json.loads(result.message)["code"]


# ---------------------------------------------------------------- 契约


@pytest.mark.asyncio
async def test_outline_basic(ws):
    _write(ws / "a.py", "def f1():\n    return 1\n\ndef f2():\n    return 2\n")
    r = await OutlineTool().execute(file="a.py", __config__=NAV_CFG, __conv_id__="c1")
    assert r.success
    d = r.data
    assert d["language"] == "python" and d["total"] == 2 and not d["has_more"]
    assert [s["name"] for s in d["symbols"]] == ["f1", "f2"]
    assert d["symbols"][0]["range"] == [1, 3]


@pytest.mark.asyncio
async def test_outline_pagination(ws):
    _write(ws / "a.py", "\n".join(f"def f{i}():\n    pass" for i in range(5)))
    r = await OutlineTool().execute(file="a.py", offset=0, limit=2, __config__=NAV_CFG)
    assert r.success
    assert len(r.data["symbols"]) == 2 and r.data["has_more"] and r.data["offset"] == 0
    r2 = await OutlineTool().execute(file="a.py", offset=2, limit=2, __config__=NAV_CFG)
    assert [s["name"] for s in r2.data["symbols"]] == ["f2", "f3"]


@pytest.mark.asyncio
async def test_outline_errors(ws):
    r = await OutlineTool().execute(file="", __config__=NAV_CFG)
    assert not r.success and _err_code(r) == "NAV_INTERNAL"
    r2 = await OutlineTool().execute(file="missing.py", __config__=NAV_CFG)
    assert not r2.success and _err_code(r2) == "NAV_NOT_FOUND"


@pytest.mark.asyncio
async def test_read_lines_semantics(ws):
    _write(ws / "a.py", "\n".join(f"line{i}" for i in range(1, 21)))
    r = await ReadLinesTool().execute(file="a.py", start_line=2, end_line=4, __config__=NAV_CFG)
    assert r.success
    d = r.data
    assert d["start_line"] == 2 and d["end_line"] == 4 and d["total_lines"] == 20
    assert d["lines"].splitlines() == ["2: line2", "3: line3", "4: line4"]
    assert not d["truncated"]


@pytest.mark.asyncio
async def test_read_lines_end_clamp(ws):
    _write(ws / "a.py", "x\n" * 5)
    r = await ReadLinesTool().execute(file="a.py", start_line=3, end_line=999, __config__=NAV_CFG)
    assert r.success and r.data["end_line"] == 5 and r.data["total_lines"] == 5


@pytest.mark.asyncio
async def test_read_lines_bad_range(ws):
    _write(ws / "a.py", "x\n")
    r = await ReadLinesTool().execute(file="a.py", start_line=5, end_line=2, __config__=NAV_CFG)
    assert not r.success and _err_code(r) == "NAV_BAD_RANGE"
    r2 = await ReadLinesTool().execute(file="a.py", start_line=0, end_line=2, __config__=NAV_CFG)
    assert not r2.success and _err_code(r2) == "NAV_BAD_RANGE"


@pytest.mark.asyncio
async def test_symbol_detail(ws):
    _write(ws / "a.py", "def f1():\n    return 1\n\ndef f2():\n    return 2\n")
    r = await SymbolDetailTool().execute(
        file="a.py", symbol_ref={"name": "f2", "kind": "function", "range": [4, 5]},
        __config__=NAV_CFG, __conv_id__="c1")
    assert r.success
    assert r.data["symbol"]["name"] == "f2"
    assert r.data["content"] == "4: def f2():\n5:     return 2"


@pytest.mark.asyncio
async def test_symbol_detail_not_found(ws):
    _write(ws / "a.py", "def f1():\n    pass\n")
    r = await SymbolDetailTool().execute(
        file="a.py", symbol_ref={"name": "nope", "kind": "function", "range": [1, 2]},
        __config__=NAV_CFG)
    assert not r.success and _err_code(r) == "NAV_SYMBOL_NOT_FOUND"


@pytest.mark.asyncio
async def test_symbol_detail_bad_ref(ws):
    _write(ws / "a.py", "def f1():\n    pass\n")
    r = await SymbolDetailTool().execute(file="a.py", symbol_ref={"name": "f1"}, __config__=NAV_CFG)
    assert not r.success and _err_code(r) == "NAV_INTERNAL"


@pytest.mark.asyncio
async def test_project_index_basic(ws):
    _write(ws / "a.py", "def f():\n    pass\n")
    (ws / ".git").mkdir()
    _write(ws / ".git" / "x.py", "def g():\n    pass\n")
    r = await ProjectIndexTool().execute(dir="", __config__=NAV_CFG)
    assert r.success
    assert r.data["total_files"] == 1
    assert r.data["files"][0]["path"].endswith("a.py")
    assert all(not f["path"].startswith(".git") for f in r.data["files"])


@pytest.mark.asyncio
async def test_error_structure(ws):
    r = await ReadLinesTool().execute(file="a.py", start_line=9, end_line=2, __config__=NAV_CFG)
    err = json.loads(r.message)
    assert set(err) >= {"code", "message", "retryable", "details"}
    assert err["retryable"] is False


# ---------------------------------------------------------------- 预算


@pytest.mark.asyncio
async def test_single_truncation(ws):
    cfg = {"nav": {"budget": {"single_tokens": 30, "cumulative_ratio": 0.5},
                   "extractor": {"max_chars": 200000, "max_symbols": 5000}}}
    _write(ws / "a.py", "\n".join(f"line number {i} with some padding" for i in range(50)))
    r = await ReadLinesTool().execute(file="a.py", start_line=1, end_line=50,
                                      __config__=cfg, __conv_id__="budget1")
    assert r.success
    assert r.data["truncated"] and r.data["next_start_line"] > 1
    assert len(r.data["lines"].splitlines()) < 50
    assert r.data["budget"]["used_tokens"] <= 30


@pytest.mark.asyncio
async def test_cumulative_exhausted(ws):
    cfg = {"nav": {"budget": {"single_tokens": 8000, "cumulative_ratio": 0.005},
                   "extractor": {"max_chars": 200000, "max_symbols": 5000}}}
    code_nav.reset_nav_budget("budget2")
    _write(ws / "a.py", "\n".join(f"line number {i} with some padding" for i in range(50)))
    r1 = await ReadLinesTool().execute(file="a.py", start_line=1, end_line=50,
                                       __config__=cfg, __conv_id__="budget2")
    assert r1.success
    r2 = await ReadLinesTool().execute(file="a.py", start_line=1, end_line=50,
                                       __config__=cfg, __conv_id__="budget2")
    assert not r2.success and _err_code(r2) == "NAV_BUDGET_EXCEEDED"


@pytest.mark.asyncio
async def test_index_free(ws):
    code_nav.reset_nav_budget("budget3")
    _write(ws / "a.py", "def f():\n    pass\n")
    await OutlineTool().execute(file="a.py", __config__=NAV_CFG, __conv_id__="budget3")
    await ProjectIndexTool().execute(dir="", __config__=NAV_CFG, __conv_id__="budget3")
    assert code_nav.nav_usage("budget3") == 0


@pytest.mark.asyncio
async def test_reset_budget(ws):
    cfg = {"nav": {"budget": {"single_tokens": 8000, "cumulative_ratio": 0.005},
                   "extractor": {"max_chars": 200000, "max_symbols": 5000}}}
    code_nav.reset_nav_budget("budget4")
    _write(ws / "a.py", "\n".join(f"line number {i} with some padding" for i in range(50)))
    await ReadLinesTool().execute(file="a.py", start_line=1, end_line=50,
                                  __config__=cfg, __conv_id__="budget4")
    r = await ReadLinesTool().execute(file="a.py", start_line=1, end_line=50,
                                      __config__=cfg, __conv_id__="budget4")
    assert not r.success
    code_nav.reset_nav_budget("budget4")
    r2 = await ReadLinesTool().execute(file="a.py", start_line=1, end_line=50,
                                       __config__=cfg, __conv_id__="budget4")
    assert r2.success


# ---------------------------------------------------------------- 提取器


def test_python_nested():
    lines = [
        "class A:",
        "    def m(self):",
        "        def inner():",
        "            return 1",
        "        return inner",
        "",
        "def top(x='{'):",
        "    return x",
    ]
    syms = code_nav.extract_symbols(lines, "python")
    kinds = {(s["name"], s["kind"]) for s in syms}
    assert kinds == {("A", "class"), ("m", "method"), ("inner", "function"), ("top", "function")}


def test_js_string_braces_not_counted():
    lines = [
        "function parse() {",
        "  const s = '{' + '}'",
        "  return s",
        "}",
    ]
    syms = code_nav.extract_symbols(lines, "javascript")
    assert syms[0]["name"] == "parse" and syms[0]["range"] == [1, 4]


def test_unclosed_degrades_confidence():
    lines = ["def broken():", "    return 1"]
    syms = code_nav.extract_symbols(lines, "python")
    assert syms[0]["confidence"] == 0.7 and syms[0]["range"] == [1, 2]


def test_one_liner_range():
    lines = ["def noop(): pass", "", "class C:", "    def m(self): pass"]
    syms = code_nav.extract_symbols(lines, "python")
    assert syms[0]["range"] == [1, 1]
    assert syms[2]["range"] == [4, 4]


def test_go_generics():
    lines = ["func Map[T any](xs []T) []T {", "    return xs", "}",
             "", "type Pair[K, V any] struct {", "    K", "    V", "}"]
    syms = code_nav.extract_symbols(lines, "go")
    assert [(s["name"], s["kind"]) for s in syms] == [("Map", "function"), ("Pair", "struct")]


def test_rust_trait_declaration_skipped():
    lines = ["pub trait Speaker {", "    fn speak(&self) -> String;", "}",
             "", "pub struct Dog;", "", "impl Speaker for Dog {",
             "    fn speak(&self) -> String {", "        String::new()", "    }", "}"]
    syms = code_nav.extract_symbols(lines, "rust")
    names = [(s["name"], s["kind"]) for s in syms]
    assert ("speak", "function") not in names
    assert ("speak", "method") in names


def test_java_static_and_for_skipped():
    lines = [
        "public class Utils {",
        "    public static String join(String[] a) {",
        "        for (int i = 0; i < a.length; i++) {",
        "            System.out.println(i);",
        "        }",
        "        return \"\";",
        "    }",
        "}",
    ]
    syms = code_nav.extract_symbols(lines, "java")
    assert [(s["name"], s["kind"]) for s in syms] == [("Utils", "class"), ("join", "method")]


def test_ts_generic_function():
    lines = ["export function createStore<T>(init: T): T {", "    return init", "}"]
    syms = code_nav.extract_symbols(lines, "typescript")
    assert syms[0]["name"] == "createStore" and syms[0]["range"] == [1, 3]


def test_js_generator_method():
    lines = ["class Stream {", "  *values() {", "    yield 1", "  }", "}"]
    syms = code_nav.extract_symbols(lines, "javascript")
    assert [(s["name"], s["kind"]) for s in syms] == [("Stream", "class"), ("values", "method")]


# ---------------------------------------------------------------- 安全


@pytest.mark.asyncio
async def test_outside_workspace_rejected(ws):
    outside = ws.parent / "outside.py"
    _write(outside, "def f():\n    pass\n")
    r = await OutlineTool().execute(file=str(outside), __config__=NAV_CFG)
    assert not r.success


@pytest.mark.asyncio
async def test_binary_rejected(ws):
    (ws / "fake.py").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    r = await OutlineTool().execute(file="fake.py", __config__=NAV_CFG)
    assert not r.success and _err_code(r) == "NAV_BINARY"


@pytest.mark.asyncio
async def test_too_large_rejected(ws):
    cfg = {"nav": {"budget": {"single_tokens": 8000, "cumulative_ratio": 0.5},
                   "extractor": {"max_chars": 100, "max_symbols": 5000}}}
    _write(ws / "big.py", "x = 1\n" * 50)
    r = await OutlineTool().execute(file="big.py", __config__=cfg)
    assert not r.success and _err_code(r) == "NAV_TOO_LARGE"


def test_cache_corrupt_rebuild(tmp_path):
    cache = tmp_path / "nav_index.json"
    cache.write_text("{corrupted json!!", encoding="utf-8")
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.py").write_text("def f():\n    pass\n", encoding="utf-8")
    idx = code_nav.build_project_index(str(src), {}, str(cache))
    assert idx["total_files"] == 1
    assert cache.exists()


def test_cache_reuse_and_incremental(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    p = src / "a.py"
    p.write_text("def f():\n    pass\n", encoding="utf-8")
    cache = str(tmp_path / "nav_index.json")
    code_nav.build_project_index(str(src), {}, cache)
    idx2 = code_nav.build_project_index(str(src), {}, cache)
    assert idx2["total_files"] == 1


# ---------------------------------------------------------------- recall 验收


def test_recall_golden():
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                    "tests", "fixtures", "nav"))
    import run_recall

    assert run_recall.main() == 0
