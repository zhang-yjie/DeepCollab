# -*- coding: utf-8 -*-
"""验收新鲜度基础设施测试（§验收设计 v2：C3 定义哈希/差量合并，C4 指纹/journal）。"""

import hashlib
import json
import os
import sys
import time

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)


def _step(i, step, verifiable="", tests=None, **kw):
    d = {"id": i, "step": step, "verifiable": verifiable, "tests": tests or [],
         "done": False}
    d.update(kw)
    return d


# ------------------------------------------------------------- C3 定义哈希

def test_normalize_step_definition_stability():
    from backend.orchestration.verification import normalize_step_definition

    a = normalize_step_definition({"step": " 写代码  ", "verifiable": "测试通过", "tests": ["t1", "t2"]})
    b = normalize_step_definition({"step": "写代码", "verifiable": "测试通过", "tests": ["t1", "t2"]})
    c = normalize_step_definition({"step": "写代码\r\n换行", "verifiable": "", "tests": []})
    d = normalize_step_definition({"step": "写代码\n换行", "verifiable": "  ", "tests": None})
    assert a == b, "去首尾空白后规范化一致"
    assert c == d, "\\r\\n→\\n 规范化一致"
    assert "tests" in json.loads(a) and json.loads(a)["tests"] == ["t1", "t2"]


def test_definition_hash_changes_with_tests_order():
    from backend.orchestration.verification import definition_hash

    h1 = definition_hash(_step(1, "读文件", tests=["a", "b"]))
    h2 = definition_hash(_step(1, "读文件", tests=["b", "a"]))
    assert h1 != h2, "tests 顺序属于定义，顺序变化视为定义变化"
    assert definition_hash({"step": "x"}) == definition_hash({"step": "x", "tests": []})


# ------------------------------------------------------------- C3 差量合并

def test_merge_keeps_verification_on_reorder():
    """N7：步骤定义不变仅重排——done/verification 跟随原步骤保留（靠唯一定义哈希）。"""
    from backend.orchestration.verification import merge_plans

    old = [
        _step(1, "步骤A", verifiable="a", tests=["t1"], done=True),
        _step(2, "步骤B", verifiable="b", tests=["t2"], done=False),
        _step(3, "步骤C", verifiable="c", tests=["t3"], done=False),
    ]
    old[0]["verification"] = {"task_id": "t1", "ref": "r1", "verified": True, "verify_note": "ok"}
    # 重排：C 挪到第 1 位（validate_plan_list 重新编号 id=1..3）
    new = [
        _step(1, "步骤C", verifiable="c", tests=["t3"]),
        _step(2, "步骤A", verifiable="a", tests=["t1"]),
        _step(3, "步骤B", verifiable="b", tests=["t2"]),
    ]
    merged = merge_plans(old, new)
    assert len(merged) == 3
    by_step = {m["step"]: m for m in merged}
    assert by_step["步骤A"]["done"] is True
    assert by_step["步骤A"]["verification"]["ref"] == "r1"
    assert by_step["步骤B"]["done"] is False
    assert "verification" not in by_step["步骤B"]
    assert "verification" not in by_step["步骤C"]


def test_merge_tests_order_change_invalidates_only_step():
    """N8：步骤 tests 顺序变化——该步骤保守失效（无验收/或 stale），其余不受影响。"""
    from backend.orchestration.verification import merge_plans

    old = [
        _step(1, "步骤A", verifiable="a", tests=["x", "y"], done=True),
        _step(2, "步骤B", verifiable="b", tests=["p", "q"], done=True),
    ]
    old[0]["verification"] = {"task_id": "tA", "ref": "rA", "verified": True}
    old[1]["verification"] = {"task_id": "tB", "ref": "rB", "verified": True}
    merged = merge_plans(old, [
        _step(1, "步骤A", verifiable="a", tests=["y", "x"]),
        _step(2, "步骤B", verifiable="b", tests=["p", "q"]),
    ])
    a, b = merged[0], merged[1]
    assert a["done"] is False, "tests 顺序变化 → 该步骤失效"
    assert isinstance(a.get("verification"), dict) and a["verification"].get("status") == "stale"
    assert b["done"] is True and b["verification"]["ref"] == "rB", "其余步骤不受影响"


def test_merge_new_and_deleted_steps():
    """新增步骤无验收记录；删除步骤验收随删（旧记录不再出现在新计划中）。"""
    from backend.orchestration.verification import merge_plans

    old = [
        _step(1, "保留", done=True),
        _step(2, "删除", done=False),
    ]
    old[0]["verification"] = {"task_id": "tK", "ref": "rK", "verified": True}
    merged = merge_plans(old, [
        _step(1, "保留"),
        _step(2, "新增步骤"),
    ])
    assert merged[0]["verification"]["ref"] == "rK"
    assert merged[0]["done"] is True
    assert "verification" not in merged[1] and merged[1]["done"] is False
    assert all(m["step"] != "删除" for m in merged), "删除步骤验收随删"


def test_merge_ambiguous_hash_conservative_stale():
    """匹配歧义保守失效：invalidation_reason=ambiguous_step_match。"""
    from backend.orchestration.verification import merge_plans

    old = [
        _step(1, "重复定义", done=True),
        _step(2, "重复定义", done=True),
    ]
    old[0]["verification"] = {"task_id": "tA", "ref": "rA", "verified": True}
    old[1]["verification"] = {"task_id": "tB", "ref": "rB", "verified": True}
    # 新计划只有一条相同定义 → 唯一哈希不成立（旧列表两条同哈希）→ 歧义失效
    merged = merge_plans(old, [_step(1, "重复定义")])
    assert merged[0]["done"] is False
    ver = merged[0].get("verification")
    assert isinstance(ver, dict) and ver.get("status") == "stale"
    assert ver.get("invalidation_reason") == "ambiguous_step_match"


def test_merge_step_key_priority():
    """step_key 显式锚点最高优先：同名步骤（不同 id/位置）仍正确携带验收。"""
    from backend.orchestration.verification import merge_plans

    old = [
        _step(1, "步骤X", step_key="key-X", done=True),
    ]
    old[0]["verification"] = {"task_id": "tX", "ref": "rX", "verified": True}
    merged = merge_plans(old, [_step(9, "步骤X", step_key="key-X")])
    assert merged[0]["done"] is True
    assert merged[0]["verification"]["ref"] == "rX"


def test_merge_step_key_definition_changed_stale():
    """step_key 相同但定义变化：step_definition_changed 失效（不迁移旧记录）。"""
    from backend.orchestration.verification import merge_plans

    old = [_step(1, "旧定义", step_key="key-A", done=True)]
    old[0]["verification"] = {"task_id": "tA", "ref": "rA", "verified": True}
    merged = merge_plans(old, [_step(1, "新定义", step_key="key-A")])
    assert merged[0]["done"] is False
    ver = merged[0].get("verification")
    assert isinstance(ver, dict) and ver.get("status") == "stale"
    assert ver.get("invalidation_reason") == "step_definition_changed"


def test_merge_does_not_reuse_old_step_or_accept_duplicate_step_key():
    from backend.orchestration.verification import merge_plans

    old = [_step(1, "A", step_key="same", done=True)]
    old[0]["verification"] = {"ref": "original"}
    merged = merge_plans(old, [
        _step(1, "A", step_key="same"),
        _step(2, "A", step_key="same"),
    ])
    assert all(item["done"] is False for item in merged)
    assert sum(item.get("verification", {}).get("ref") == "original" for item in merged) <= 1


# ------------------------------------------------------------- C4 文件指纹 / journal

def test_fingerprint_file_present_and_missing(tmp_path):
    from backend.orchestration.verification import fingerprint_file

    f = tmp_path / "a.txt"
    f.write_text("hello", encoding="utf-8")
    fp = fingerprint_file(str(f), str(tmp_path))
    assert fp["state"] == "present"
    assert fp["sha256"] == hashlib.sha256(b"hello").hexdigest()
    assert fp["path"] == os.path.normcase(str(f))
    missing = fingerprint_file(str(tmp_path / "nope.txt"), str(tmp_path))
    assert missing["state"] == "missing"


def test_fingerprint_link_escape_rejected(tmp_path):
    """符号链接逃逸拒绝：link 指向工作区外 → state=link_escape。"""
    from backend.orchestration.verification import fingerprint_file

    outside = tmp_path.parent / "outside_target.txt"
    outside.write_text("secret", encoding="utf-8")
    link = tmp_path / "link.txt"
    try:
        os.symlink(str(outside), str(link))
    except (OSError, NotImplementedError):
        pytest.skip("symlink 不可用（Windows 需要特权）")
    fp = fingerprint_file(str(link), str(tmp_path))
    assert fp["state"] == "link_escape", "逃逸符号链接必须拒绝"


def test_mutation_journal_monotonic_seq_and_conv_id(tmp_path):
    """N4：journal 条目 seq 全局单调且带 conv_id（append/read_since/max_seq）。"""
    from backend.orchestration.verification import MutationJournal

    jp = os.path.join(str(tmp_path), "mutations", "journal.jsonl")
    j = MutationJournal(jp)
    s1 = j.append("conv-A", "apply_patch", ["backend/a.py"], workspace=str(tmp_path))
    s2 = j.append("conv-B", "command", ["backend/b.py"], workspace=str(tmp_path))
    assert s2 > s1, "seq 必须全局单调"
    jr = MutationJournal(jp)
    assert jr.max_seq() == s2, "重开 journal 后 max_seq 从文件恢复"
    entries = jr.read_since(0)
    assert len(entries) == 2
    assert entries[0]["conv_id"] == "conv-A"
    assert entries[0]["tool"] == "apply_patch"
    assert entries[0]["targets"] == [os.path.normcase(str(tmp_path / "backend" / "a.py"))]
    after = jr.read_since(s1)
    assert len(after) == 1 and after[0]["conv_id"] == "conv-B"


def test_mutation_journal_cross_instance_unique_seq(tmp_path):
    from backend.orchestration.verification import MutationJournal

    path = str(tmp_path / "journal.jsonl")
    first = MutationJournal(path).append("a", "apply_patch", ["a.py"], str(tmp_path))
    second = MutationJournal(path).append("b", "apply_patch", ["b.py"], str(tmp_path))
    assert first == 1 and second == 2


def test_mutation_journal_concurrent_instances_unique_seq(tmp_path):
    """[4-1] 多个 MutationJournal 实例并发追加仍生成唯一严格递增序号。

    每线程独立实例、同路径 journal 文件、Barrier 对齐起跑制造竞争；
    全部返回 seq 去重排序后必须恰好是 1..N*M（无重复、无空洞）。
    """
    import threading
    from backend.orchestration.verification import MutationJournal

    path = str(tmp_path / "journal.jsonl")
    n_threads, per = 8, 25
    results = []
    results_lock = threading.Lock()
    barrier = threading.Barrier(n_threads)

    def worker(idx):
        j = MutationJournal(path)  # 每个线程独立实例（跨实例并发）
        barrier.wait()
        local = []
        for i in range(per):
            s = j.append(f"conv-{idx}", "apply_patch", [f"f{idx}_{i}.py"], str(tmp_path))
            local.append(s)
        with results_lock:
            results.extend(local)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert None not in results, "落盘失败不应返回 None（seq 分配必须在锁内完成）"
    assert len(results) == n_threads * per
    seqs = sorted(results)
    assert seqs == list(range(1, n_threads * per + 1)), (
        f"并发追加 seq 必须唯一且严格递增，实际前 10 个: {seqs[:10]}"
    )


def test_mutation_journal_failure_marks_unreliable(monkeypatch, tmp_path):
    from backend.orchestration.verification import MutationJournal, check_verification_freshness

    journal = MutationJournal(str(tmp_path / "journal.jsonl"))
    monkeypatch.setattr(os, "fsync", lambda _fd: (_ for _ in ()).throw(OSError("disk")))
    assert journal.append("a", "apply_patch", ["a.py"], str(tmp_path)) is None
    assert journal.healthy() is False
    fresh, reason, _ = check_verification_freshness(
        {"files": {}, "watch_roots": [str(tmp_path)]}, journal=journal,
    )
    assert fresh is False and reason == "journal_unreliable"


def test_check_freshness_legacy_patch_keys_unverifiable():
    """N9：旧版只有 patch_keys 的验收记录：一次性按 legacy_unverifiable 失效。"""
    from backend.orchestration.verification import check_verification_freshness

    legacy = {"task_id": "t", "ref": "r", "patch_keys": ["call_1"], "verified": True}
    fresh, reason, changed = check_verification_freshness(legacy)
    assert fresh is False
    assert reason == "legacy_unverifiable"


def test_check_freshness_file_changed(tmp_path):
    """文件 SHA-256 变化 → 验收过期（stale 语义：file_changed + changed_paths）。"""
    from backend.orchestration.verification import check_verification_freshness, fingerprint_file

    f = tmp_path / "code.py"
    f.write_text("v1", encoding="utf-8")
    snap = fingerprint_file(str(f), str(tmp_path))
    verif = {"files": {snap["path"]: snap}, "watch_roots": [snap["path"]]}
    fresh, reason, changed = check_verification_freshness(verif, workspace=str(tmp_path))
    assert fresh is True
    f.write_text("v2 changed!", encoding="utf-8")
    fresh, reason, changed = check_verification_freshness(verif, workspace=str(tmp_path))
    assert fresh is False and reason == "file_changed"
    assert snap["path"] in changed


def test_check_freshness_unknown_or_error_state_fails_closed(tmp_path):
    from backend.orchestration.verification import check_verification_freshness

    path = os.path.normcase(str(tmp_path / "bad"))
    for state in ("error", "link_escape", "unknown"):
        fresh, reason, changed = check_verification_freshness({
            "files": {path: {"path": path, "state": state}}, "watch_roots": [],
        })
        assert fresh is False and reason == "file_changed" and path in changed


def test_directory_manifest_detects_external_change(tmp_path):
    from backend.orchestration.verification import check_verification_freshness, fingerprint_file

    root = tmp_path / "src"
    root.mkdir()
    (root / "a.py").write_text("v1", encoding="utf-8")
    snap = fingerprint_file(str(root), str(tmp_path))
    assert snap["state"] == "dir" and snap["sha256"]
    (root / "a.py").write_text("v2", encoding="utf-8")
    fresh, reason, _ = check_verification_freshness({
        "files": {snap["path"]: snap}, "watch_roots": [],
    }, workspace=str(tmp_path))
    assert fresh is False and reason == "file_changed"


def test_check_freshness_missing_to_present(tmp_path):
    """登记时缺失的文件被创建 → 验收过期。"""
    from backend.orchestration.verification import check_verification_freshness, fingerprint_file

    f = tmp_path / "new_file.py"
    snap = fingerprint_file(str(f), str(tmp_path))
    assert snap["state"] == "missing"
    verif = {"files": {snap["path"]: snap}, "watch_roots": [snap["path"]]}
    f.write_text("x", encoding="utf-8")
    fresh, reason, changed = check_verification_freshness(verif, workspace=str(tmp_path))
    assert fresh is False and reason == "file_changed"


def test_check_freshness_journal_hit(tmp_path):
    """journal 增量命中 watch_roots → 验收过期（journal_hit + 命中路径）。"""
    from backend.orchestration.verification import MutationJournal, check_verification_freshness

    jp = os.path.join(str(tmp_path), "mutations", "journal.jsonl")
    j = MutationJournal(jp)
    # 验收登记时的 mutation_seq
    s0 = j.append("conv-A", "apply_patch", ["backend/app.py"], workspace=str(tmp_path))
    verif = {
        "mutation_seq": s0,
        "files": {},
        "watch_roots": [str(tmp_path / "backend")],
    }
    fresh, reason, changed = check_verification_freshness(
        verif, workspace=str(tmp_path), mutation_seq=s0, journal=j,
    )
    assert fresh is True, "验收点之后的 journal 增量才算命中"
    # 验收后主模型又改了 backend 下文件
    j.append("conv-main", "apply_patch", ["backend/app.py"], workspace=str(tmp_path))
    fresh, reason, changed = check_verification_freshness(
        verif, workspace=str(tmp_path), mutation_seq=s0, journal=MutationJournal(jp),
    )
    assert fresh is False and reason == "journal_hit"
    assert any(t.endswith(os.path.join("backend", "app.py")) for t in changed)


def test_check_freshness_stale_record_reported():
    """status=stale 的记录原样报告（invalidation_reason + changed_paths 保留）。"""
    from backend.orchestration.verification import check_verification_freshness

    stale = {"status": "stale", "invalidation_reason": "step_definition_changed",
             "changed_paths": ["a.py"]}
    fresh, reason, changed = check_verification_freshness(stale)
    assert fresh is False and reason == "step_definition_changed"
    assert changed == ["a.py"]


def test_patch_op_targets_extraction():
    """apply_patch 写目标提取：Add/Update/Replace/Delete File 四类操作全部命中。"""
    from backend.tools.subtask_tool import _patch_op_targets

    patch = (
        "*** Begin Patch\n"
        "*** Add File: src/new.py\n"
        "+x\n"
        "*** Update File: src/app.py\n"
        "@@\n"
        "-a\n"
        "+b\n"
        "*** Replace: src/big.py\n"
        "@@\n"
        "  x\n"
        "*** Between:\n"
        "  y\n"
        "+z\n"
        "*** Delete File: src/old.py\n"
        "*** End Patch\n"
    )
    targets = _patch_op_targets(patch)
    assert targets == ["src/new.py", "src/app.py", "src/big.py", "src/old.py"]


def test_command_redirect_targets_extraction():
    """command 重定向目标提取（过滤比较符噪声，保留路径特征 token）。"""
    from backend.tools.subtask_tool import _command_redirect_targets

    targets = _command_redirect_targets(
        'python build.py > out.log 2>&1 && type "a b.txt" >> result.txt'
    )
    assert "out.log" in targets and "result.txt" in targets
    assert not any(">" in t for t in targets), "过滤比较符噪声"
