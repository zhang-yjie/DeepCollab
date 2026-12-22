"""迭代 12（v3.20，详细设计 07）：画像与项目记忆重构——单测。

覆盖（对应详细设计 07 §8 验收标准）：
1. 偏好设置往返：PUT /api/config {"preferences": {...}} → GET 一致；非 dict 拒绝
2. 偏好注入：preferences 非空 → build_messages 含偏好 system 消息且位于 skill 之后；
   为空不出现；notes 超上限截断
3. 项目记忆 API：PUT 写文件 → GET 读回一致；content="" 重置；路径未配置 exists=false
4. 项目记忆注入：文件存在 → build_messages 含项目记忆 system 消息（顺序：项目记忆 → 偏好）；
   不存在不出现；超长截断
5. turn 级缓存：同 turn 连续两次 build_messages，项目文件读取只发生一次（monkeypatch 计数）
6. 僵尸清理：grep user_profile|upsert_profile|get_profile_row|update_profile_hint|
   profile_last_msg_id|get_dirty_conversations|profile_md_cache_var 在 backend/ 与 src/
   零命中（迁移代码除外）；老库迁移真实单测（表/列清理 + 数据保留 + 备份落盘）
7. 提示词一致性：system-core.md 优先级无 profile 层级、含「冲突以用户当前说法为准」原则

单测纯机械，0 真实 API 调用。
"""

from conftest import api_headers
import json
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

from backend.core.context import reset_turn_state  # noqa: E402
from backend.orchestration.fsm import (  # noqa: E402
    FsmContext,
    _inject_memory_notes,
    build_messages,
)
from backend.orchestration.state import PipelineState  # noqa: E402


def _mk_mm(tmp=None):
    from backend.memory.store import MemoryManager

    if tmp is None:
        tmp = tempfile.mkdtemp(prefix="dc_iter12_")
    return MemoryManager(data_dir=tmp), tmp


def _mk_runtime(tmp):
    """REST 测试运行时：SUPERGUY_DATA_DIR 隔离 + main 模块注入内存 store。"""
    from backend.memory.store import MemoryManager

    import backend.main as main_mod

    main_mod.memory = MemoryManager(data_dir=tmp)
    main_mod.store = None
    return main_mod


def _mk_ctx(mm, tmp, cfg, user_message="继续"):
    conv_id = mm.create_conversation()["id"]
    ctx = FsmContext(websocket=None, memory=mm, llm_manager=None, config=cfg,
                     conv_id=conv_id, user_message=user_message, workspace=tmp)
    return conv_id, ctx


def _cfg(**overrides):
    cfg = {
        "preferences": {"notes": ""},
        "project_memory_path": "",
        "context": {},
    }
    cfg.update(overrides)
    return cfg


def _mem_sys_msgs(msgs):
    """build_messages 结果中记忆注入的 system 消息（项目记忆/用户偏好）。"""
    return [m for m in msgs if m.get("role") == "system" and m.get("content", "").startswith("## 项目记忆") or
            m.get("role") == "system" and m.get("content", "").startswith("## 用户偏好")]




def test_preferences_api_roundtrip(monkeypatch):
    """PUT /api/config {"preferences": {...}} → GET 返回一致；只收 notes，language / reasoning_language 被丢弃。"""
    from fastapi.testclient import TestClient

    import backend.main as main_mod

    tmp = tempfile.mkdtemp(prefix="dc_i12_pref_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    _mk_runtime(tmp)
    client = TestClient(main_mod.app, headers=api_headers())

    
    r = client.get("/api/config")
    assert r.json()["preferences"] == {"notes": ""}, "默认 preferences 仅 notes（思考语言项已移除）"

    
    r = client.put("/api/config", json={"preferences": {"notes": "回复要简短"}})
    assert r.json().get("ok"), r.text
    r = client.get("/api/config")
    prefs = r.json()["preferences"]
    assert prefs["notes"] == "回复要简短"

    
    r = client.put("/api/config", json={"preferences": {"language": "English", "notes": "保持简短"}})
    assert r.json().get("ok"), r.text
    prefs = client.get("/api/config").json()["preferences"]
    assert prefs["notes"] == "保持简短" and "language" not in prefs, "language 应被丢弃，notes 应更新"

    r = client.put("/api/config", json={"preferences": {"reasoning_language": "english", "notes": "保持简短"}})
    assert r.json().get("ok"), r.text
    prefs = client.get("/api/config").json()["preferences"]
    assert "reasoning_language" not in prefs, "思考语言项已移除，PUT 不应落盘该键"


def test_preferences_api_rejects_non_dict(monkeypatch):
    """PUT /api/config preferences 非 dict → 拒绝（不落盘）。"""
    from fastapi.testclient import TestClient

    import backend.main as main_mod

    tmp = tempfile.mkdtemp(prefix="dc_i12_pref2_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    _mk_runtime(tmp)
    client = TestClient(main_mod.app, headers=api_headers())

    r = client.put("/api/config", json={"preferences": "不是字典"})
    assert r.json().get("ok"), "非法类型应被忽略而不是报错（白名单浅合并只接受 dict）"
    prefs = client.get("/api/config").json()["preferences"]
    assert prefs == {"notes": ""}, "非 dict 应被拒绝，配置保持默认"




def test_preferences_inject_after_skill():
    """preferences 非空 → build_messages 含偏好 system 消息且位于动态层（v3.63：skill 层已退役）。"""
    mm, tmp = _mk_mm()
    cfg = _cfg(preferences={"notes": "回复要简短"})
    conv_id, ctx = _mk_ctx(mm, tmp, cfg)
    reset_turn_state()
    msgs = build_messages(PipelineState(conv_id=conv_id), ctx)
    prefs_msgs = [m for m in msgs if "## 用户偏好" in m.get("content", "")]
    assert prefs_msgs, "preferences 非空应注入偏好 system 消息"
    idx = msgs.index(prefs_msgs[0])
    
    assert idx > 0, "偏好注入应位于恒定前缀之后"
    
    assert "回复要简短" in prefs_msgs[0]["content"]


def test_preferences_inject_empty_skipped():
    """preferences 为空（或仅空白）→ 0 注入。"""
    mm, tmp = _mk_mm()
    cfg = _cfg(preferences={"notes": "   "})
    conv_id, ctx = _mk_ctx(mm, tmp, cfg)
    reset_turn_state()
    msgs = build_messages(PipelineState(conv_id=conv_id), ctx)
    assert not _mem_sys_msgs(msgs) or not any("## 用户偏好" in m.get("content", "") for m in msgs), \
        "空偏好不应注入"


def test_preferences_notes_truncated():
    """notes 超 1000 字符 → 截断并注明。"""
    from backend.orchestration.fsm import PREFERENCES_NOTES_LIMIT

    mm, tmp = _mk_mm()
    cfg = _cfg(preferences={"notes": "长" * 1200})
    conv_id, ctx = _mk_ctx(mm, tmp, cfg)
    reset_turn_state()
    msgs = build_messages(PipelineState(conv_id=conv_id), ctx)
    pref = next(m for m in msgs if "## 用户偏好" in m.get("content", ""))
    assert "用户偏好已截断" in pref["content"], "超长 notes 应截断并注明"
    body = pref["content"].replace("## 用户偏好（用户显式设置，非推断）", "")
    assert len(body) <= PREFERENCES_NOTES_LIMIT + 40, "截断后长度应受上限约束"




def test_project_memory_api_write_read_reset(monkeypatch):
    """PUT 写文件 → GET 读回一致；content="" 重置；路径未配置 exists=false。"""
    from fastapi.testclient import TestClient

    import backend.main as main_mod

    tmp = tempfile.mkdtemp(prefix="dc_i12_pm_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    _mk_runtime(tmp)
    client = TestClient(main_mod.app, headers=api_headers())

    
    r = client.get("/api/project-memory")
    data = r.json()
    assert data["path"].endswith(".deepcollab/memory/project.md") or data["path"].endswith(".deepcollab\\memory\\project.md")
    assert data["exists"] is False and data["content"] == ""

    
    content = "# 项目记忆\n\n## 目标\n完成 Deep Collab 迭代 12\n\n## 约束\n禁止直接改生产库"
    r = client.put("/api/project-memory", json={"content": content})
    assert r.json().get("ok"), r.text
    r = client.get("/api/project-memory")
    data = r.json()
    assert data["exists"] is True and data["content"] == content
    assert data["updated_at"], "应有 updated_at（文件 mtime）"

    
    r = client.put("/api/project-memory", json={"content": ""})
    assert r.json().get("ok"), r.text
    data = client.get("/api/project-memory").json()
    assert data["exists"] is False and data["content"] == ""


def test_project_memory_api_validation(monkeypatch):
    """PUT 非法 body：content 非字符串拒绝；超 20000 字符拒绝。"""
    from fastapi.testclient import TestClient

    import backend.main as main_mod

    tmp = tempfile.mkdtemp(prefix="dc_i12_pm2_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    _mk_runtime(tmp)
    client = TestClient(main_mod.app, headers=api_headers())

    r = client.put("/api/project-memory", json={"content": 123})
    assert not r.json().get("ok"), "content 非字符串应拒绝"
    r = client.put("/api/project-memory", json={"content": "x" * 20001})
    assert not r.json().get("ok"), "超长 content 应拒绝"




def test_project_memory_inject_order():
    """文件存在 → build_messages 含项目记忆 system 消息，顺序：项目记忆 → 偏好。"""
    mm, tmp = _mk_mm()
    from backend.memory.files import save_memory_file

    from backend.memory.files import resolve_project_memory_path

    path = resolve_project_memory_path(_cfg(), tmp)
    save_memory_file(path, "# 项目记忆\n\n## 目标\n完成迭代 12")
    cfg = _cfg(preferences={"notes": "回复要简短"})
    conv_id, ctx = _mk_ctx(mm, tmp, cfg)
    reset_turn_state()
    msgs = build_messages(PipelineState(conv_id=conv_id), ctx)
    proj = [m for m in msgs if "## 项目记忆" in m.get("content", "")]
    pref = [m for m in msgs if "## 用户偏好" in m.get("content", "")]
    assert proj and pref, "项目记忆与偏好都应注入"
    assert msgs.index(proj[0]) < msgs.index(pref[0]), "顺序：项目记忆 → 偏好"


def test_project_memory_inject_missing_skipped():
    """文件不存在/内容为空 → 项目记忆不注入。"""
    mm, tmp = _mk_mm()
    cfg = _cfg(preferences={"notes": "回复要简短"})
    conv_id, ctx = _mk_ctx(mm, tmp, cfg)
    reset_turn_state()
    msgs = build_messages(PipelineState(conv_id=conv_id), ctx)
    assert not any("## 项目记忆" in m.get("content", "") for m in msgs), "文件不存在不应注入"


def test_project_memory_inject_truncated():
    """项目记忆超 1500 字符 → 截断并注明。"""
    from backend.orchestration.fsm import PROJECT_MEMORY_LIMIT

    mm, tmp = _mk_mm()
    from backend.memory.files import resolve_project_memory_path, save_memory_file

    save_memory_file(resolve_project_memory_path(_cfg(), tmp), "# 项目记忆\n\n" + "事实" * 2000)
    conv_id, ctx = _mk_ctx(mm, tmp, _cfg())
    reset_turn_state()
    msgs = build_messages(PipelineState(conv_id=conv_id), ctx)
    proj = next(m for m in msgs if "## 项目记忆" in m.get("content", ""))
    assert "项目记忆已截断" in proj["content"], "超长项目记忆应截断并注明"




def test_turn_level_cache_reads_once(monkeypatch):
    """同 turn 连续两次 build_messages：项目记忆文件读取只发生一次（按路径计数，全局记忆读取不计入）。"""
    import backend.memory.files as files_mod

    mm, tmp = _mk_mm()
    path = files_mod.resolve_project_memory_path(_cfg(), tmp)
    files_mod.save_memory_file(path, "# 项目记忆\n\n## 目标\n测试缓存")
    cfg = _cfg(preferences={"notes": "回复要简短"})
    conv_id, ctx = _mk_ctx(mm, tmp, cfg)

    reads = {"n": 0}
    orig_load = files_mod.load_memory_file

    def _counted_load(p):
        if p == path:
            reads["n"] += 1
        return orig_load(p)

    monkeypatch.setattr(files_mod, "load_memory_file", _counted_load)
    reset_turn_state()
    state = PipelineState(conv_id=conv_id)
    build_messages(state, ctx)
    build_messages(state, ctx)  
    assert reads["n"] == 1, f"同 turn 项目文件应只读一次，实际 {reads['n']}"
    
    reset_turn_state()
    build_messages(state, ctx)
    assert reads["n"] == 2, "跨 turn 应重新读取"




def test_legacy_db_migration():
    """老库迁移（生产数据风险最高路径）：带 user_profile 表 + profile_last_msg_id 列的
    老库被 MemoryManager 打开 → 表/列清理、会话数据保留、非空画像行备份。"""
    import sqlite3

    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_i12_mig_")
    db = os.path.join(tmp, "chat.db")
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL, workspace TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE conversations (id TEXT PRIMARY KEY, title TEXT DEFAULT '', scenario TEXT DEFAULT 'general', parent_id TEXT DEFAULT NULL, project_id TEXT DEFAULT NULL, model TEXT DEFAULT '', expertise TEXT DEFAULT '', profile_last_msg_id INTEGER DEFAULT 0, role_overrides TEXT DEFAULT '', skill TEXT DEFAULT '', last_compress_id INTEGER DEFAULT 0, compress_consecutive INTEGER DEFAULT 0, last_fold_msg_id INTEGER DEFAULT 0, reading_notes TEXT DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, FOREIGN KEY (project_id) REFERENCES projects(id));
        CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT NOT NULL, msg_type TEXT DEFAULT 'normal', source TEXT DEFAULT 'direct', created_at TEXT NOT NULL, FOREIGN KEY (conversation_id) REFERENCES conversations(id));
        CREATE TABLE user_profile (id INTEGER PRIMARY KEY CHECK (id = 1), data TEXT NOT NULL DEFAULT '{}', hint TEXT NOT NULL DEFAULT '', hint_profile_sig TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL);
        INSERT INTO conversations (id, title, created_at, updated_at, profile_last_msg_id) VALUES ('c1', '老会话', 'now', 'now', 5);
        INSERT INTO user_profile (id, data, updated_at) VALUES (1, '{"x":1}', 'now');
    """)
    conn.commit()
    conn.close()

    mm = MemoryManager(data_dir=tmp)
    cols = [r[1] for r in mm.conn.execute("PRAGMA table_info(conversations)").fetchall()]
    tables = [r[0] for r in mm.conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
    assert "profile_last_msg_id" not in cols, "老库僵尸列应被 DROP"
    assert "user_profile" not in tables, "老库画像表应被 DROP"
    rows = mm.conn.execute("SELECT id, title FROM conversations").fetchall()
    assert [tuple(r) for r in rows] == [("c1", "老会话")], "会话数据应保留"
    backup = os.path.join(tmp, "legacy_profile_backup.json")
    assert os.path.isfile(backup), "非空画像行应备份"
    with open(backup, "r", encoding="utf-8") as f:
        saved = json.load(f)
    assert saved and saved[0][1] == '{"x":1}', "备份应含原画像 data"


def test_zombie_code_cleaned():
    """僵尸画像标识在 backend/ 与 src/ 零命中（迁移代码除外）。"""
    patterns = [
        "user_profile", "upsert_profile", "get_profile_row", "update_profile_hint",
        "profile_last_msg_id", "get_dirty_conversations", "profile_md_cache",
        "get_messages_after", "get_summary_messages",
    ]
    
    def _is_migration_line(line: str, pat: str) -> bool:
        if re.search(r"\bDROP\b|\bALTER\b", line, re.IGNORECASE):
            return True
        if "SELECT * FROM user_profile" in line:
            return True
        return "existing_cols" in line and pat in line

    hits = []
    for root in ("backend", "src"):
        for dirpath, dirnames, filenames in os.walk(os.path.join(BACKEND_ROOT, root)):
            dirnames[:] = [d for d in dirnames if d not in ("__pycache__", "node_modules")]
            for fn in filenames:
                if not (fn.endswith(".py") or fn.endswith(".ts") or fn.endswith(".tsx")
                        or fn.endswith(".md") or fn.endswith(".css")):
                    continue
                p = os.path.join(dirpath, fn)
                try:
                    with open(p, "r", encoding="utf-8", errors="ignore") as f:
                        text = f.read()
                except OSError:
                    continue
                for i, line in enumerate(text.splitlines(), 1):
                    for pat in patterns:
                        if pat in line and not _is_migration_line(line, pat):
                            hits.append(f"{p}:{i}: {line.strip()}")
    assert not hits, "僵尸画像残留：\n" + "\n".join(hits)


def test_system_core_no_profile_hierarchy():
    """system-core.md 无 profile 层级残留（指令层级声明已整体移除）。"""
    p = os.path.join(BACKEND_ROOT, "backend", "prompts", "core", "system-core.md")
    text = open(p, "r", encoding="utf-8").read()
    assert "profile" not in text.lower(), "system-core 不应含 profile 层级"
    assert "优先级从高到低" not in text, "指令层级声明已移除（用户拍板）"
