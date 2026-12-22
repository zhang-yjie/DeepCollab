import json
import sqlite3
import sys

DB = r"D:\soft\deepCollab\DeepCollab\data\chat.db"

conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
conn.row_factory = sqlite3.Row
cur = conn.cursor()

print("=== tables ===")
tables = [r[0] for r in cur.execute(
    "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
print(json.dumps(tables, ensure_ascii=False))

print("\n=== latest conversations ===")
convs = cur.execute(
    "SELECT id, title, scenario, created_at, updated_at FROM conversations "
    "ORDER BY updated_at DESC LIMIT 5").fetchall()
for c in convs:
    print(dict(c))

latest = convs[0]["id"] if convs else None
print(f"\n=== latest conv messages: {latest} ===")
msgs = cur.execute(
    "SELECT id, role, msg_type, source, created_at, length(content) AS len, "
    "substr(content, 1, 300) AS preview FROM messages "
    "WHERE conversation_id = ? ORDER BY id", (latest,)).fetchall()
for m in msgs:
    d = dict(m)
    d["preview"] = d["preview"].replace("\n", " ")
    print(json.dumps(d, ensure_ascii=False))

print("\n=== collaboration_runs (latest conv) ===")
runs = cur.execute(
    "SELECT run_id, conv_id, skill_id, activation_mode, status, current_stage_id, "
    "created_at, updated_at FROM collaboration_runs WHERE conv_id = ? "
    "ORDER BY created_at DESC", (latest,)).fetchall()
for r in runs:
    print(dict(r))

print("\n=== collaboration_runs (all, latest 10) ===")
runs_all = cur.execute(
    "SELECT run_id, conv_id, skill_id, activation_mode, status, created_at, updated_at "
    "FROM collaboration_runs ORDER BY created_at DESC LIMIT 10").fetchall()
for r in runs_all:
    print(dict(r))

conn.close()

conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
conn.row_factory = sqlite3.Row
cur = conn.cursor()

print("\n=== skill_instances (all) ===")
try:
    rows = cur.execute("SELECT * FROM skill_instances ORDER BY rowid DESC LIMIT 10").fetchall()
    print(f"count={len(rows)}")
    for r in rows:
        print(dict(r))
except Exception as e:
    print("ERR", e)

print("\n=== skill_events (all, latest 20) ===")
try:
    rows = cur.execute("SELECT * FROM skill_events ORDER BY rowid DESC LIMIT 20").fetchall()
    print(f"count={len(rows)}")
    for r in rows:
        d = dict(r)
        for k, v in list(d.items()):
            if isinstance(v, str) and len(v) > 200:
                d[k] = v[:200] + "..."
        print(json.dumps(d, ensure_ascii=False))
except Exception as e:
    print("ERR", e)

conn.close()
