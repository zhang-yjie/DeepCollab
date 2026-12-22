# -*- coding: utf-8 -*-
"""写入真实配置：deepseek + opencode（mimo）两个 api key、inspector 切 mimo-v2.5、L1 开启。

- 清理 test_iter9 测试残留（provider "a"、temperature 0.3）
- deepseek.api_key / opencode-go / opencode-zen api_key 从环境变量读取（DC_DEEPSEEK_KEY / DC_OPENCODE_KEY），
  未设置时保留现有值（不覆盖已有 key）
- roles.inspector → provider_id=opencode-go, model=mimo-v2.5（§12#52 定稿）
- knowledge_base.semantic_enabled = true（L1 默认打开，§12#51）

backend/data/ 已在 .gitignore（含 key 的 config.json 不入库）；本脚本不硬编码 key（防 git 泄露）。
"""
import json
import os

CFG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "backend", "data", "config.json")
CFG = os.path.normpath(CFG)

DEEPSEEK_KEY = os.environ.get("DC_DEEPSEEK_KEY", "").strip()
OPENCODE_KEY = os.environ.get("DC_OPENCODE_KEY", "").strip()

with open(CFG, encoding="utf-8") as f:
    cfg = json.load(f)


cfg["providers"] = [p for p in cfg.get("providers", []) if p.get("id") != "a"]
if cfg.get("temperature") == 0.3:
    cfg["temperature"] = 0.7
cfg.pop("force_skill", None)


providers = cfg.setdefault("providers", [])
by_id = {p.get("id"): p for p in providers if isinstance(p, dict)}
for pid in ("deepseek",):
    p = by_id.get(pid)
    if p is None:
        p = {"id": pid, "base_url": "https://api.deepseek.com/v1", "api_key": "", "api_format": "chat_completions"}
        providers.append(p)
    if DEEPSEEK_KEY:
        p["api_key"] = DEEPSEEK_KEY
for pid in ("opencode-go", "opencode-zen"):
    p = by_id.get(pid)
    if p is None:
        p = {"id": pid, "api_key": ""}
        providers.append(p)
    if OPENCODE_KEY:
        p["api_key"] = OPENCODE_KEY


roles = cfg.setdefault("roles", {})
insp = roles.setdefault("inspector", {})
insp["provider_id"] = "opencode-go"
insp["model"] = "mimo-v2.5"


kb = cfg.setdefault("knowledge_base", {})
kb["semantic_enabled"] = True

with open(CFG, "w", encoding="utf-8") as f:
    json.dump(cfg, f, indent=2, ensure_ascii=False)

print("config.json 更新完成：")
print("  providers:", [p.get("id") for p in cfg["providers"]])
print("  deepseek key:", ("set" if by_id.get("deepseek", {}).get("api_key") else "missing"))
print("  opencode key:", "set" if cfg["providers"][0].get("api_key", "") or any(p.get("id") == "opencode-go" and p.get("api_key") for p in cfg["providers"]) else "missing")
print("  inspector:", json.dumps(cfg["roles"].get("inspector"), ensure_ascii=False))
print("  semantic_enabled:", kb.get("semantic_enabled"))
