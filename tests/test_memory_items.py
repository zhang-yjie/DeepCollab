# -*- coding: utf-8 -*-
"""memory_items 建表与 upsert_memory_item 幂等性（记忆设计阶段 C 最小步）。"""
import sqlite3
import tempfile

from backend.memory.store import MemoryManager


def test_upsert_idempotent():
    """同 (project_id, content_hash) 两次写入返回相同 id，且仅保留 1 条 active。"""
    tmp = tempfile.mkdtemp(prefix="dc_mem_items_")
    mm = MemoryManager(tmp)
    id1 = mm.upsert_memory_item(
        project_id='p1', kind='convention', subject='测试命令', content='使用 pytest tests/'
    )
    id2 = mm.upsert_memory_item(
        project_id='p1', kind='convention', subject='测试命令', content='使用 pytest tests/'
    )
    assert id1 == id2
    count = mm.conn.execute(
        "SELECT COUNT(*) FROM memory_items WHERE status='active'"
    ).fetchone()[0]
    assert count == 1


def test_conflict_supersedes(tmp_path):
    """同 project_id 同 subject 不同 content 两次 upsert：旧项 superseded、新项 active。"""
    mm = MemoryManager(str(tmp_path))
    mm.conn.row_factory = sqlite3.Row
    old_id = mm.upsert_memory_item(
        project_id='p1', kind='convention', subject='部署方式', content='使用 Docker 部署'
    )
    new_id = mm.upsert_memory_item(
        project_id='p1', kind='convention', subject='部署方式', content='使用 K8s 部署'
    )
    assert old_id != new_id
    old_status = mm.conn.execute(
        "SELECT status FROM memory_items WHERE id=?", (old_id,)
    ).fetchone()[0]
    new_status = mm.conn.execute(
        "SELECT status FROM memory_items WHERE id=?", (new_id,)
    ).fetchone()[0]
    assert old_status == 'superseded'
    assert new_status == 'active'
    active_ids = [item['id'] for item in mm.get_active_memory_items('p1')]
    assert new_id in active_ids
    assert old_id not in active_ids


def test_retract_removes_from_active(tmp_path):
    """retract 后该项从 active 移除，并以 retracted 状态保留。"""
    mm = MemoryManager(str(tmp_path))
    mm.conn.row_factory = sqlite3.Row
    item_id = mm.upsert_memory_item(
        project_id='p1', kind='preference', subject='编辑器', content='VS Code'
    )
    assert mm.retract_memory_item(item_id) is True
    active_ids = [item['id'] for item in mm.get_active_memory_items('p1')]
    assert item_id not in active_ids
    retracted = mm.list_memory_items(project_id='p1', status='retracted')
    assert any(item['id'] == item_id for item in retracted)
    status = mm.conn.execute(
        "SELECT status FROM memory_items WHERE id=?", (item_id,)
    ).fetchone()[0]
    assert status == 'retracted'


def test_kind_and_limit_filter(tmp_path):
    """kind 过滤只返回对应种类；limit 限制返回条数。"""
    mm = MemoryManager(str(tmp_path))
    mm.conn.row_factory = sqlite3.Row
    mm.upsert_memory_item(project_id='p1', kind='convention', subject='s1', content='c1')
    mm.upsert_memory_item(project_id='p1', kind='preference', subject='s2', content='c2')
    mm.upsert_memory_item(project_id='p1', kind='decision', subject='s3', content='c3')
    conventions = mm.get_active_memory_items('p1', kind='convention')
    assert len(conventions) == 1
    assert conventions[0]['kind'] == 'convention'
    for i in range(4):
        mm.upsert_memory_item(
            project_id='p1', kind='convention', subject=f'新增约定{i}', content=f'内容{i}'
        )
    limited = mm.get_active_memory_items('p1', limit=2)
    assert len(limited) <= 2


def test_source_tracking(tmp_path):
    """upsert 传入的 source_type/source_id 会随记忆项返回。"""
    mm = MemoryManager(str(tmp_path))
    mm.conn.row_factory = sqlite3.Row
    mm.upsert_memory_item(
        project_id='p1', kind='decision', subject='技术选型', content='用 Python',
        source_type='user', source_id='message:123',
    )
    items = mm.get_active_memory_items('p1')
    assert len(items) == 1
    assert items[0]['source_type'] == 'user'
    assert items[0]['source_id'] == 'message:123'
