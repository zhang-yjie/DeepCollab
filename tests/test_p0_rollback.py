# -*- coding: utf-8 -*-
"""第二批测试计划 #14：三类回滚实测（缺口 F1/P2）。

覆盖（三类回滚 100% 实测成功）：
1. config 写坏 → 重启回退 .bak（S-7；交叉验证 test_p0_key_faults 已覆盖单测，
   此处补「损坏 → 回退 .bak → 修复后恢复正常」完整链路）
2. kill-9 → checkpoint 双缓冲读 B（meta.A 损坏/缺失 → 读 B；A/B 全坏 → None
   不抛异常）；journal 损坏截断；digest 不一致 → degraded；超龄放弃恢复
3. 画像表退役备份恢复（v3.20 迁移：非空画像表备份 legacy_profile_backup.json，
   备份文件可恢复读取——交叉验证 test_iter12 的迁移测试）

单测纯机械，0 真实 API 调用。
"""

import json
import os
import sys
import tempfile

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.orchestration.checkpoint import CheckpointManager  # noqa: E402


def _ckpt(tmp, cfg=None):
    os.makedirs(tmp, exist_ok=True)
    return CheckpointManager(str(tmp), "conv-rb-1", cfg)




def test_meta_a_corrupt_reads_b():
    tmp = tempfile.mkdtemp(prefix="dc_rb_ab_")
    cm = _ckpt(tmp)
    meta = {"conv_id": "conv-rb-1", "turn": 3, "mode": "solo", "status": "running",
            "token_total": 100, "digest": "abc", "seq": 2}
    cm.write_meta(meta)

    
    a = cm.read_meta()
    assert a and a["turn"] == 3

    
    with open(cm.meta_paths[0], "w", encoding="utf-8") as f:
        f.write('{"conv_id": "conv-rb-1", "turn": 3, "statu')
    b = cm.read_meta()
    assert b and b["turn"] == 3 and b["status"] == "running", "损坏 A 应回退读 B"

    
    os.remove(cm.meta_paths[0])
    assert cm.read_meta()["turn"] == 3


def test_meta_a_and_b_both_corrupt_returns_none():
    tmp = tempfile.mkdtemp(prefix="dc_rb_ab_bad_")
    cm = _ckpt(tmp)
    cm.write_meta({"conv_id": "conv-rb-1", "turn": 1, "status": "running"})
    for p in cm.meta_paths:
        with open(p, "w", encoding="utf-8") as f:
            f.write("{broken json!!")
    assert cm.read_meta() is None, "A/B 全坏应返回 None（不抛异常）"


def test_meta_conv_id_mismatch_ignored():
    """meta 内容 conv_id 不匹配（串号残留）→ 视为无效跳过。"""
    tmp = tempfile.mkdtemp(prefix="dc_rb_ab_mis_")
    cm = _ckpt(tmp)
    cm.write_meta({"conv_id": "conv-rb-1", "turn": 1, "status": "running"})
    
    with open(cm.meta_paths[0], "w", encoding="utf-8") as f:
        json.dump({"conv_id": "other-conv", "turn": 9, "status": "running"}, f)
    b = cm.read_meta()
    assert b and b["conv_id"] == "conv-rb-1", "串号 A 应被跳过，读 B"




def test_journal_corrupt_line_truncates():
    tmp = tempfile.mkdtemp(prefix="dc_rb_jnl_")
    cm = _ckpt(tmp)
    cm.mark_started(turn=1, mode="solo", token_total=0)
    cm.append_journal({"seq": 1, "role": "assistant", "content": "第一轮"})
    cm.append_journal({"seq": 2, "role": "assistant", "content": "第二轮"})
    cm.append_journal({"seq": 3, "role": "assistant", "content": "第三轮"})

    
    with open(cm.journal_path, "r", encoding="utf-8") as f:
        lines = f.readlines()
    lines[1] = '{"seq": 2, "role": "assistant", "content": "第二轮'  
    with open(cm.journal_path, "w", encoding="utf-8") as f:
        f.writelines(lines)

    entries = cm.read_journal()
    assert [e["seq"] for e in entries] == [1], f"损坏行应截断（后续全丢），实际 {[e['seq'] for e in entries]}"


def test_journal_digest_mismatch_degrades():
    """journal 内容被篡改（digest 不一致）→ degraded=True（历史库兜底重建）。"""
    tmp = tempfile.mkdtemp(prefix="dc_rb_dig_")
    cm = _ckpt(tmp)
    cm.mark_started(turn=1, mode="solo", token_total=10)
    cm.append_journal({"seq": 1, "role": "assistant", "content": "正常内容"})

    
    with open(cm.journal_path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"seq": 2, "role": "assistant", "content": "篡改行"}) + "\n")

    rec = cm.pending_recovery()
    assert rec is not None
    assert rec["degraded"] is True, "digest 不一致应标 degraded"
    assert rec["entries"], "entries 仍可读（历史库兜底重建的数据源）"


def test_checkpoint_stale_abandons_recovery():
    """检查点超龄（max_age_hours）→ 放弃恢复（返回 None，不误恢复旧现场）。"""
    import time

    tmp = tempfile.mkdtemp(prefix="dc_rb_stale_")
    cm = _ckpt(tmp, {"checkpoint": {"enabled": True, "max_age_hours": 0.0001}})
    cm.mark_started(turn=1, mode="solo", token_total=0)
    cm.append_journal({"seq": 1, "role": "assistant", "content": "旧现场"})

    time.sleep(0.5)  
    assert cm.pending_recovery() is None, "超龄检查点应放弃恢复"
    
    cm2 = _ckpt(tempfile.mkdtemp(prefix="dc_rb_fresh_"))
    cm2.mark_started(turn=1, mode="solo", token_total=0)
    cm2.append_journal({"seq": 1, "role": "assistant", "content": "新现场"})
    assert cm2.pending_recovery() is not None




def test_config_corrupt_bak_fallback_then_repair(monkeypatch):
    tmp = tempfile.mkdtemp(prefix="dc_rb_cfg_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    from backend.config import load_config, save_config

    cfg = load_config()
    cfg["providers"][0]["api_key"] = "sk-rb-keep-123456"
    save_config(cfg)

    
    with open(os.path.join(tmp, "config.json"), "w", encoding="utf-8") as f:
        f.write('{"providers": [')
    cfg2 = load_config()
    keys = [p.get("api_key") for p in cfg2.get("providers", []) if p.get("id") == "deepseek"]
    assert "sk-rb-keep-123456" in keys, ".bak 回退应保留旧配置"

    
    cfg3 = load_config()
    cfg3["providers"][0]["api_key"] = "sk-rb-fixed-654321"
    save_config(cfg3)
    cfg4 = load_config()
    keys4 = [p.get("api_key") for p in cfg4.get("providers", []) if p.get("id") == "deepseek"]
    assert "sk-rb-fixed-654321" in keys4, "修复后应恢复正常"
    assert os.path.exists(os.path.join(tmp, "config.json.bak"))




def test_legacy_profile_backup_restorable():
    """画像表退役时备份 legacy_profile_backup.json——备份内容完整可恢复读取。"""
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_rb_prof_")
    
    mm0 = MemoryManager(data_dir=tmp)
    mm0.create_conversation()
    mm0.conn.execute("CREATE TABLE user_profile (id INTEGER PRIMARY KEY, data TEXT)")
    mm0.conn.execute("INSERT INTO user_profile (data) VALUES (?)", ('{"偏好": "简洁回答"}',))
    mm0.conn.commit()
    mm0.conn.close()

    mm = MemoryManager(data_dir=tmp)  

    backup = os.path.join(tmp, "legacy_profile_backup.json")
    assert os.path.exists(backup), "非空画像表应备份"
    with open(backup, encoding="utf-8") as f:
        rows = json.load(f)
    assert rows and any("简洁回答" in str(r) for r in rows), "备份内容应完整可恢复"

    
    tables = [r[0] for r in mm.conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    assert "user_profile" not in tables, "画像表应被清理"
    n_conv = mm.conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
    assert n_conv >= 1, "会话数据不应丢失"
