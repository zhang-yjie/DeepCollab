"""金标集 9/10：会话基础 CRUD。

验证：会话创建/列表/删除可执行——进化会话（系统优化）依赖此能力。
"""
import pytest
from conftest import make_env


@pytest.mark.evolve_core
def test_session_crud(tmp_path):
    """创建 → 查询 → 删除 流程完整。"""
    mm, st, ws = make_env(str(tmp_path))

    
    conv = mm.create_conversation()
    assert conv["id"]
    cid = conv["id"]

    
    conv2 = mm.get_conversation(cid)
    assert conv2 is not None
    assert conv2["id"] == cid

    
    convs = mm.list_conversations()
    ids = [c["id"] for c in convs]
    assert cid in ids

    
    mm.delete_conversation(cid)
    assert mm.get_conversation(cid) is None
