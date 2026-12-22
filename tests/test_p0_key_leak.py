# -*- coding: utf-8 -*-
"""第一批测试计划 #6：日志脱敏检查脚本（scripts/check_key_leak.py）自测（缺口 C16/P2）。

验收方法（抽查 3 类失败路径）：构造含 key 明文的 trace 落库文件 / 日志文件 /
临时输出 → 脚本检出；干净产物 / config.json（合法存储）/ 短假 key → 不误报。
"""
import os
import sqlite3
import sys

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)
sys.path.insert(0, os.path.join(BACKEND_ROOT, "scripts"))

from check_key_leak import check_root, scan_bytes  # noqa: E402

REAL_KEY = "sk-" + "a1b2c3d4e5f6a7b8c9d0e1f2"  




def test_detect_in_trace_db(tmp_path):
    """trace 落库（SQLite）含 key 明文 → 检出。"""
    db = tmp_path / "trace.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE conversation_trace (id INTEGER PRIMARY KEY, payload_json TEXT)")
    conn.execute("INSERT INTO conversation_trace (payload_json) VALUES (?)",
                 (f'{{"kind": "llm_error", "detail": "auth failed with {REAL_KEY}"}}',))
    conn.commit()
    conn.close()

    hits = check_root(str(tmp_path))
    assert any("trace.db" in h and "sk-" in h for h in hits), f"trace 落库应检出，实际 {hits}"


def test_detect_in_log_file(tmp_path):
    """日志文件含 key 明文 → 检出。"""
    log = tmp_path / "backend.log"
    log.write_text(f"2026-08-01 10:00:00 ERROR auth failed: {REAL_KEY}\n", encoding="utf-8")

    hits = check_root(str(tmp_path))
    assert any("backend.log" in h for h in hits)


def test_detect_in_tmp_output(tmp_path):
    """临时输出（.out/.tmp 非 config 前缀）含 key 明文 → 检出。"""
    out = tmp_path / "pytest.out"
    out.write_text(f"llm error: invalid api key {REAL_KEY}\n", encoding="utf-8")

    hits = check_root(str(tmp_path))
    assert any("pytest.out" in h for h in hits)




def test_config_json_exempt(tmp_path):
    """config.json / config.json.bak 是 key 合法存储 → 豁免不误报。"""
    (tmp_path / "config.json").write_text(f'{{"providers": [{{"api_key": "{REAL_KEY}"}}]}}', encoding="utf-8")
    (tmp_path / "config.json.bak").write_text(f'{{"providers": [{{"api_key": "{REAL_KEY}"}}]}}', encoding="utf-8")

    hits = check_root(str(tmp_path))
    assert hits == [], f"config.json/.bak 应豁免，实际 {hits}"


def test_short_fake_key_not_flagged(tmp_path):
    """测试夹具常用短假 key（sk-test 等）不误报（阈值 16）。"""
    log = tmp_path / "backend.log"
    log.write_text("provider api_key=sk-test, sk-good, sk-bad, sk-fixed\n", encoding="utf-8")

    hits = check_root(str(tmp_path))
    assert hits == [], f"短假 key 不应误报，实际 {hits}"


def test_clean_dir_no_hits(tmp_path):
    """干净产物 → 无命中。"""
    log = tmp_path / "backend.log"
    log.write_text("info: llm ok, tokens=123\n", encoding="utf-8")

    assert check_root(str(tmp_path)) == []


def test_scan_bytes_threshold():
    """scan_bytes 阈值：sk- 后 ≥ min_len-3 字符才命中；掩码 **** 不命中。"""
    assert scan_bytes(b"key=sk-1234567890abcdef")          
    assert scan_bytes(b'{"api_key": "sk-12345678"}')       
    assert not scan_bytes(b"key=sk-short")
    assert not scan_bytes(b'"api_key": "****1234"')        
