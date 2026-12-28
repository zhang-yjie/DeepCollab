"""Config store — 纯持久化键值存储 + 旧结构迁移。

本模块只负责：
- config.json 的读写
- 旧扁平字段 → providers/roles 结构的迁移
- 默认配置

不感知 provider 语义（base_url/model 知识归 llm 模块）、
不感知角色→凭证解析（归 resolver 模块）。
"""

import json
import logging
import os
import secrets
import threading
import uuid

from backend.llm.providers import get_builtin_providers, find_provider

logger = logging.getLogger(__name__)

_BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def get_data_dir() -> str:
    env = os.environ.get("SUPERGUY_DATA_DIR")
    if env:
        return env
    return os.path.join(_BACKEND_ROOT, "data")


def get_uploads_dir() -> str:
    """上传/生成图片落盘根目录（与 main.py UPLOAD_ROOT 同源，backend/data/uploads）。

    注意：与 get_data_dir() 不同，历史上 UPLOAD_ROOT 不随 SUPERGUY_DATA_DIR
    迁移（已落盘文件的 /api/uploads 服务路径锚定 backend/data），保持同语义。
    """
    return os.path.join(_BACKEND_ROOT, "data", "uploads")


def get_config_file() -> str:
    """config.json 路径（运行时计算，不缓存）。

    联调实证 2026-08-04：此前 DATA_DIR/CONFIG_FILE 在模块 import 时计算并缓存，
    测试进程里先加载的测试模块（如 test_memory → backend.memory.store → backend.config）
    会把真实路径固化；其后 test_data_safety 设置 SUPERGUY_DATA_DIR 隔离对
    CONFIG_FILE 无效 → B2 并发保存测试直写真实 backend/data/config.json，
    api_key 全部丢失（provider-11/n=11 指纹）。改为每次调用读 env，隔离在
    save_config 前设置即生效，与模块加载顺序无关。
    """
    return os.path.join(get_data_dir(), "config.json")


def get_local_token_file() -> str:
    return os.path.join(get_data_dir(), "local_token")




_local_token_cache: str | None = None
_local_token_lock = threading.Lock()


_save_lock = threading.Lock()





_DEFAULT_ROLES = {
    "main":      {"provider_id": "deepseek", "model": "deepseek-v4-flash", "name": "大哥", "dot": "大", "multimodal": True, "chinese_think": True},
    "expert":    {"provider_id": "deepseek", "model": "deepseek-v4-flash", "name": "专家", "dot": "专", "multimodal": True, "chinese_think": False},
    "worker":    {"provider_id": "deepseek", "model": "deepseek-v4-flash", "name": "牛马", "dot": "牛", "multimodal": True, "chinese_think": True},
    "subtask":   {"provider_id": "deepseek", "model": "deepseek-v4-flash", "name": "临时工", "dot": "临", "multimodal": True, "chinese_think": True},
    "inspector": {"provider_id": "deepseek", "model": "deepseek-v4-flash", "name": "评审员", "dot": "评", "multimodal": True, "chinese_think": False},
}

DEFAULT_CHINESE_THINK = {
    key: bool(role.get("chinese_think", True)) for key, role in _DEFAULT_ROLES.items()
}

DEFAULT_CONFIG = {
    "inspector_enabled": True,
    
    
    
    
    "trace_enabled": False,          
    "trace_full_payload": False,     
    "trace_buffer_size": 2000,       
    "auto_authorize": False,  
    "notify_turn_end": True,
    
    
    "permission_mode": "yolo",
    
    "confirm_mode": "regular",
    
    
    
    "scenes": {},
    
    
    
    "command_allow_prefixes": [],
    "mcp_servers": [],
    "providers": get_builtin_providers(),
    "roles": json.loads(json.dumps(_DEFAULT_ROLES)),
    "temperature": 0.3,
    
    
    "llm": {
        "max_input_tokens": 600000,  
                                     
        "max_tokens": 100000,        
                                     
        "mid_turn_compact_enabled": True,  
                                           
        "mid_turn_compact_ratio": 0.75,    
                                            
        "mid_turn_compact_keep_rounds": 3,  
                                            
    },
    
    
    
    
    "reasoning_retry": {
        "temperature": 1.0,   
        "top_p": 1.0,         
    },
    
    "orchestration": {
        "auto_pipeline": True,   
        "mode": "collaborate",   
        
        "plan_review_enabled": True,
        
        "explore": {
            "enabled": True,           
            "auto_downgrade": True,    
            "downgrade_after_attempts": 2,  
        },
    },
    
    "global_memory_path": "",
    "project_memory_path": "",
    
    
    "knowledge_base_dir": "",
    "web_search": {
        "deepseek_enabled": False,
        "deepseek_api_key": "",
    },
    "image_gen": {
        "source": "custom",
        "provider_id": "",
        "base_url": "",
        "api_key": "",
        "model": "",
        "mode": "sync",
        "size": "1280x1280",
        "quality": "",
        "watermark": None,
        "async": {
            "poll_interval_s": 2,
            "timeout_s": 180,
        },
    },
    "video_gen": {
        "protocol": "zhipu",
        "provider_id": "",
        "base_url": "",
        "api_key": "",
        "model": "",
        "size": "1920x1080",
        "duration": 5,
        "fps": 30,
        "with_audio": False,
        "quality": "",
        "async": {
            "poll_interval_s": 5,
            "timeout_s": 600,
        },
    },
    "databases": {
        "connections": [],
        "max_rows": 200,
        "timeout_s": 15,
    },
    "preferences": {
        "notes": "",
    },
    
    
    "api_key": "",
    "model": "deepseek-v4-flash",
    "subtask_model": "deepseek-v4-flash",
    "base_url": "https://api.deepseek.com/v1",
    "reviewer_enabled": True,
    "reviewer_model": "deepseek-v4-flash",
    "reviewer_api_key": "",
    "reviewer_base_url": "https://api.deepseek.com/v1",
    
    
    
    
    "reasoning_effort": "high",
    "reasoning_mapping": {
        "软件开发": "max",
        "文学创作": "max",
        "文档整理": "high",
        "头脑风暴": "max",
        "知识充电": "max",
        "知识问答": "low",
        "系统优化": "max",
    },
    
    "budget": {
        
        
        "default_cost_budget": None,
        
        "notice_ratio": 0.60,
        "warn_ratio": 0.75,
        
        
        
    },
    "context": {
        
        
        
        
        
        
        "compress_turns": 12,           
        "compress_ratio": 0.6,          
        "max_context_tokens": 600000,   
        
        "keep_recent_turns": 6,         
        "compress_stride": 6,           
        "compress_safe_ratio": 0.4,     
        "pyramid_merge_factor": 4,       
        "user_input_limit": 3000,        
        "summary_pyramid": True,         

        
        
        "reset_fold_turns": 3,          
        "reset_fold_keep_recent": 2,    
        "compress_pause_limit": 2,      
        
        "fold_index": True,             
        "fold_index_max_tags": 10,      
        "fold_index_max_sections": 8,    
        "facts_extract": True,           
        "facts_max_candidates": 5,       
        "reasoning_roundtrip": "tools_only",  
                                              
        "doc": {                              
            "mention_window": 3,              
            "quiescent_rounds": 5,            
            "max_files": 2,                   
            "max_chars": 20000                
        },
    },
    
    "knowledge_base": {
        "index_dir": "kb/",          
        "semantic_enabled": False,   
        "semantic_model": "BAAI/bge-small-zh-v1.5",
        "semantic_dims": 512,
        "top_k": 8,
        "rrf_k": 60,
    },
    
    "nav": {
        "budget": {"single_tokens": 8000, "cumulative_ratio": 0.5},
        "extractor": {"max_chars": 5000000, "max_symbols": 5000},
    },
    
    
    
    "reading": {
        "direct_chars": 20000,            
        "strategy_chars": 200000,         
        "batch_tokens": 120000,           
        "max_strategy_chars": 5000000,    
        "default_strategy": "fallback",
        "fallback_summary_chars": 20000,  
        "max_batches": 50,                
    },
    
    "llm_retry": {
        "retry_window_s": 120.0,   
        "backoff_base_s": 2.0,     
        "backoff_max_s": 8.0,      
    },
    "guards": {
        
        "force_split_msg_chars": 20000,
        "force_split_max_attachments": 1,
        "force_split_max_files": 1,
        
        "upgrade_to_collab_ctx_chars": 20000,
        
        "max_test_loop": 3,
        
        "max_delegate_iters": 10,
        
        
        "subtask_timeout_s": 300,
        "subtask_turnin_budget_s": 180,
        "subtask_segment_ratio": 0.7,
        "subtask_max_tool_iters": 2500,
        "max_tool_iters": 2500,
        "tool_result_token_limit": 4000,
        "degenerate_detect_enabled": True,
        "degenerate_window_chars": 3000,
        "degenerate_min_chars": 2000,
        "degenerate_compress_ratio": 0.08,
        "degenerate_repeat_block_chars": 64,
        "degenerate_slide_dedup_ratio": 0.20,
        "degenerate_check_chars": 1024,
        "degenerate_check_interval_s": 0.5,
        "degenerate_retry_max": 2,
        "command_timeout_s": 1800,
        "command_idle_timeout_s": 120,
        "command_stagnant_window_s": 60,
        "command_stagnant_min_lines": 10,
        "command_stagnant_min_bytes": 4096,
        "command_stall_kill_s": 600,
        "command_timeout_hard_max_s": 7200,
        "command_progress_interval_s": 10,
        "subtask_command_cap_s": 1800,
        
        
        
        
        "max_write_tokens": 10000,
        
        "max_repeat_tool_calls": 3,
        
        "subtask_contract_max_tokens": 8192,
        
        "review_max_count": 1,
    },
    
    "checkpoint": {
        "enabled": True,
        "auto_resume": True,         
        "auto_resume_max": 3,        
        "max_age_hours": 24,         
        "journal_max_bytes": 1048576,
        "journal_replay_max_entries": 60,
    },
    "review": {
        "plan_review_once": True,
        "deliver_review_once": True,
    },
    
    
    
    "cognitive_hints": (
        "- 复杂需求先复述用户的要求，讲出自己的理解，为什么用户这样说或做\n"
        "- 当用户所说内容与你推理情况矛盾时，可以先在正文中停下来确认当前的真实情况\n"
        "- 你所有的回答必须有据可依，不得评感觉或猜测进行作答\n"
        "- 正文内容要言简意赅，一两句能说清的，不要说两句\n"
        "- 用大白话解释，再陈列事实和证据"
    ),
}


def _migrate_legacy(cfg: dict) -> dict:
    """把旧的扁平字段迁移到 providers/roles 结构。

    迁移仅在首次（cfg 缺少 providers 或 roles）执行；执行后旧字段保留不删，
    以保证向后兼容与回滚安全。后续读取统一走 providers/roles。
    """
    providers = cfg.get("providers")
    roles = cfg.get("roles")

    if not providers:
        providers = get_builtin_providers()
        
        ds = find_provider(providers, "deepseek")
        if ds is not None and cfg.get("base_url"):
            ds["base_url"] = cfg["base_url"]
        if ds is not None and cfg.get("api_key"):
            ds["api_key"] = cfg["api_key"]
        cfg["providers"] = providers

    if not roles:
        roles = {}
        
        roles["main"] = {
            "provider_id": "deepseek",
            "model": cfg.get("model", "deepseek-v4-flash"),
        }
        
        roles["subtask"] = {
            "provider_id": "deepseek",
            "model": cfg.get("subtask_model", cfg.get("model", "deepseek-v4-flash")),
        }
        
        roles["planner"] = {"provider_id": "deepseek", "model": "deepseek-v4-flash"}
        
        r_model = cfg.get("reviewer_model", "deepseek-v4-flash")
        r_url = cfg.get("reviewer_base_url", "https://api.deepseek.com/v1")
        r_key = cfg.get("reviewer_api_key", "")
        r_pid = "deepseek"  
        roles["inspector"] = {"provider_id": r_pid, "model": r_model}
        
        if (r_url and r_url != "https://opencode.ai/zen/v1") or r_key:
            existing = find_provider(cfg["providers"], "inspector")
            if existing is None:
                cfg["providers"].append({
                    "id": "inspector",
                    "name": "检查员（迁移自旧评审员）",
                    "builtin": False,
                    "base_url": r_url,
                    "api_key": r_key,
                    "models": [
                        {"name": r_model, "label": r_model},
                    ],
                })
            r_pid = "inspector"
            roles["inspector"] = {"provider_id": r_pid, "model": r_model}

        cfg["roles"] = roles

    
    if "inspector_enabled" not in cfg:
        cfg["inspector_enabled"] = cfg.get("reviewer_enabled", True)

    return cfg


def _ensure_builtin_providers(cfg: dict) -> None:
    """确保所有内置供应商都存在，并把端点对齐内置预设。

    内置供应商（builtin=true 且 id 在预设中）的 base_url / api_format /
    name 以代码预设为准——用户拍板（2026-09 第 2 轮）：mimo-v2.5 必须直连
    官网，老用户 config.json 中遗留的旧端点（如 opencode 中转）下次加载
    即被刷成官网直连；api_key 保留用户现值。用户拍板（2026-09 第 3 轮）：
    models 不再重置，「同步模型」结果与用户删除语义以 config.json 为准，
    预设新增模型由同步带入。内置供应商按预设顺序重排；
    自定义供应商（builtin 非 true）保持在内置之后，相对顺序不变。

    内置模型的推理档位格式（thinking_map）同样以预设为源：config.json 里已有
    的内置模型条目缺该字段时按预设补齐；用户已声明的不覆盖，被删的模型不复活。
    """
    providers = cfg.get("providers", [])
    existing_ids = {p.get("id") for p in providers}
    for builtin in get_builtin_providers():
        if builtin["id"] not in existing_ids:
            providers.append(builtin)
    presets = {p["id"]: p for p in get_builtin_providers()}
    for p in providers:
        preset = presets.get(p.get("id"))
        if not preset or not p.get("builtin"):
            continue
        p["name"] = preset["name"]
        p["base_url"] = preset["base_url"]
        p["api_format"] = preset["api_format"]
        preset_models = {m.get("name"): m for m in (preset.get("models") or []) if isinstance(m, dict)}
        for m in (p.get("models") or []):
            if not isinstance(m, dict):
                continue
            pm = preset_models.get(m.get("name"))
            tm = pm.get("thinking_map") if isinstance(pm, dict) else None
            if tm and "thinking_map" not in m:
                m["thinking_map"] = json.loads(json.dumps(tm))
    order = {p["id"]: i for i, p in enumerate(get_builtin_providers())}
    builtins_sorted = sorted(
        [p for p in providers if p.get("builtin") and p.get("id") in order],
        key=lambda p: order[p["id"]],
    )
    customs = [p for p in providers if not (p.get("builtin") and p.get("id") in order)]
    cfg["providers"] = builtins_sorted + customs



_REMOVED_BUILTIN_PROVIDERS = {"glm", "opencode-zen"}
_FALLBACK_PROVIDER_ID = "deepseek"
_REMOVED_PROVIDER_MODEL_FALLBACK = {"deepseek-v4-flash-free": "deepseek-v4-flash"}


def _prune_removed_builtin_providers(cfg: dict) -> None:
    """移除已废弃的内置供应商（如 glm），并把指向它的角色回落默认供应商。"""
    providers = cfg.get("providers", [])
    if not providers:
        return
    cfg["providers"] = [p for p in providers if p.get("id") not in _REMOVED_BUILTIN_PROVIDERS]
    roles = cfg.get("roles") or {}
    changed = False
    for r in roles.values():
        if isinstance(r, dict) and r.get("provider_id") in _REMOVED_BUILTIN_PROVIDERS:
            r["provider_id"] = _FALLBACK_PROVIDER_ID
            r["model"] = _REMOVED_PROVIDER_MODEL_FALLBACK.get(r.get("model"), r["model"])
            changed = True
    if changed:
        cfg["roles"] = roles
MASKED_KEY_MARK = "****"


def mask_api_key(key: str) -> str:
    """api_key 掩码：露前 4 + 后 4 位，中间 ****；空值原样返回。"""
    k = str(key or "").strip()
    if not k:
        return ""
    if len(k) <= 8:
        return MASKED_KEY_MARK + k[-2:]
    return k[:4] + MASKED_KEY_MARK + k[-4:]


def is_masked_key(key) -> bool:
    """判断是否掩码值（含 **** 标记）。真实 API key 字符集不含该序列。"""
    return MASKED_KEY_MARK in str(key or "")


DB_DEFAULT_PORTS = {
    "mysql": 3306,
    "postgresql": 5432,
    "oracle": 1521,
    "redis": 6379,
    "mongodb": 27017,
}


def mask_secret(value) -> str:
    """数据库口令掩码：仅露尾部 4 位，空值与已掩码值原样返回。"""
    v = str(value or "")
    if not v or is_masked_key(v):
        return v
    return f"{MASKED_KEY_MARK}{v[-4:]}" if len(v) > 4 else f"{MASKED_KEY_MARK}{v}"


def _merge_providers(existing: list, incoming: list) -> list:
    """把前端传来的 providers 合并进现有配置（替代整体替换）。

    背景：前端 saveSettings 全量回传 providers；若前端拿到过期/未加载完成的
    state（api_key 为空串、缺失自定义 provider），整体替换会把已保存的
    api_key 与自定义供应商冲掉，导致重启后凭证「偶发丢失」。

    规则：
    - 按 id 合并：前端字段覆盖同 id 已有 provider；但前端 api_key 为空串时
      保留已有非空 key（空串不覆盖非空，防丢 key）。
    - 前端未出现的 provider（含自定义）：全部保留，不删除。
      删除只走 /api/config 的显式 deleted_providers 通道（见 update_config），
      避免把「前端过期 state」误判为「用户主动删除」。
    """
    incoming_map = {
        p.get("id"): p for p in incoming
        if isinstance(p, dict) and p.get("id")
    }
    existing_map = {
        p.get("id"): p for p in existing
        if isinstance(p, dict) and p.get("id")
    }

    merged = {}
    for pid, inc in incoming_map.items():
        old = existing_map.get(pid) or {}
        item = {**old, **inc}
        
        
        inc_key = str(inc.get("api_key") or "").strip()
        if inc_key and is_masked_key(inc_key):
            inc_key = ""
        if not inc_key and str(old.get("api_key") or "").strip():
            item["api_key"] = old["api_key"]
        merged[pid] = item
    
    for pid, old in existing_map.items():
        merged.setdefault(pid, old)
    return list(merged.values())


def _merge_roles(existing: dict, incoming: dict) -> dict:
    """按角色 key 合并（与 _merge_providers 同思路，防前端过期 state 冲掉角色绑定）。

    背景：update_config 曾整体替换 cfg["roles"]；若前端 settings 尚未加载完成
    （fetchSettings 失败/未返回）就点保存，会把磁盘上已保存的角色绑定冲成默认值，
    表现为重启后「模型设置被重置」。

    规则：
    - 前端 roles 为空 dict：直接返回现有（空 roles 不覆盖，防 fetch 未完成即保存）。
    - 按角色 key 合并：前端同 key 的绑定字段覆盖已有绑定；前端未出现的角色全部保留
      （roles 只改绑定、无删除通道，不删除角色）。
    """
    if not incoming:
        return dict(existing)
    merged = dict(existing)
    for rk, rb in incoming.items():
        if not isinstance(rb, dict):
            continue
        old = merged.get(rk)
        if isinstance(old, dict):
            merged[rk] = {**old, **rb}
        else:
            merged[rk] = rb
    return merged


def ensure_dirs():
    os.makedirs(get_data_dir(), exist_ok=True)


def _merge_db_connections(existing: list, incoming: list) -> list:
    """按 id 合并数据库连接：前端口令为空或掩码时保留已存口令，未出现的连接不删除。"""
    incoming_map = {}
    for raw in incoming or []:
        if not isinstance(raw, dict):
            continue
        cid = str(raw.get("id") or "").strip()
        if cid:
            incoming_map[cid] = raw
    existing_map = {
        str(c.get("id")): c for c in (existing or [])
        if isinstance(c, dict) and c.get("id")
    }
    merged = {}
    for cid, inc in incoming_map.items():
        old = existing_map.get(cid) or {}
        item = {**old, **inc}
        pwd = str(inc.get("password") or "")
        if pwd and is_masked_key(pwd):
            pwd = ""
        if not pwd:
            item["password"] = str(old.get("password") or "")
        merged[cid] = item
    for cid, old in existing_map.items():
        merged.setdefault(cid, old)
    return list(merged.values())


def _ensure_reasoning_mapping_defaults(merged: dict) -> None:
    """对已有 config.json 的 reasoning_mapping 做增量补全（不覆盖用户已改的值）。"""
    
    rm = merged.get("reasoning_mapping")
    if not isinstance(rm, dict):
        rm = {}
    for scene, effort in DEFAULT_CONFIG["reasoning_mapping"].items():
        rm.setdefault(scene, effort)
    
    for old_name, new_name in (("商务办公", "文档整理"), ("阅读学习", "知识充电")):
        if old_name in rm and new_name not in rm:
            rm[new_name] = rm[old_name]
    merged["reasoning_mapping"] = rm


def _ensure_role_chinese_think_defaults(merged: dict) -> None:
    """对已有 config.json 的 roles 做 chinese_think 增量补全（显式布尔不覆盖）。

    旧配置（v3.94 及以前）的 roles 无该字段：按角色默认表补齐，专家/评审员为关，
    其余为开；未知角色默认开。补全只影响内存视图，落盘由前端保存时回传显式值。
    """
    roles = merged.get("roles")
    if not isinstance(roles, dict):
        return
    roles = json.loads(json.dumps(roles))
    for key, role_cfg in roles.items():
        if isinstance(role_cfg, dict) and not isinstance(role_cfg.get("chinese_think"), bool):
            role_cfg["chinese_think"] = DEFAULT_CHINESE_THINK.get(key, True)
    merged["roles"] = roles


_LLM_LEGACY_KEYS = ("frequency_penalty", "presence_penalty")


def _ensure_llm_fuse_defaults(merged: dict) -> None:
    """对已有 config.json 的 llm 段做 v3.70 熔断收敛迁移。"""
    llm = merged.get("llm")
    if not isinstance(llm, dict):
        merged["llm"] = json.loads(json.dumps(DEFAULT_CONFIG["llm"]))
        return
    if any(k in llm for k in _LLM_LEGACY_KEYS):
        logger.info(
            "config: llm 段含退役键（%s）→ 整体重置为新默认 max_input_tokens=%s/max_tokens=%s",
            "/".join(k for k in _LLM_LEGACY_KEYS if k in llm),
            DEFAULT_CONFIG["llm"]["max_input_tokens"], DEFAULT_CONFIG["llm"]["max_tokens"],
        )
        merged["llm"] = json.loads(json.dumps(DEFAULT_CONFIG["llm"]))
        return
    for k, v in DEFAULT_CONFIG["llm"].items():
        llm.setdefault(k, v)


_RETRY_LEGACY_KEYS = ("max_attempts", "fallback_enabled")


def _ensure_llm_retry_defaults(merged: dict) -> None:
    """对已有 config.json 的 llm_retry 段做 v3.97 窗口化迁移。

    max_attempts（次数封顶）与 fallback_enabled（备用 provider 降级链）语义已退役：
    存在任一退役键时整体重置为新默认（120s 窗口 + 2s 起指数退避封顶 8s），避免旧
    max_attempts 被误当作有效配置；无退役键时仅补齐缺失键（不覆盖用户已改的值）。
    """
    retry = merged.get("llm_retry")
    if not isinstance(retry, dict):
        merged["llm_retry"] = json.loads(json.dumps(DEFAULT_CONFIG["llm_retry"]))
        return
    if any(k in retry for k in _RETRY_LEGACY_KEYS):
        logger.info(
            "config: llm_retry 段含退役键（%s）→ 整体重置为新默认 retry_window_s=%s/backoff_max_s=%s",
            "/".join(k for k in _RETRY_LEGACY_KEYS if k in retry),
            DEFAULT_CONFIG["llm_retry"]["retry_window_s"],
            DEFAULT_CONFIG["llm_retry"]["backoff_max_s"],
        )
        merged["llm_retry"] = json.loads(json.dumps(DEFAULT_CONFIG["llm_retry"]))
        return
    for k, v in DEFAULT_CONFIG["llm_retry"].items():
        retry.setdefault(k, v)


def _ensure_web_search_defaults(merged: dict) -> None:
    ws = merged.get("web_search")
    if not isinstance(ws, dict):
        ws = {}
    for k, v in DEFAULT_CONFIG["web_search"].items():
        ws.setdefault(k, v)
    if not isinstance(ws.get("deepseek_enabled"), bool):
        ws["deepseek_enabled"] = False
    ws["deepseek_api_key"] = str(ws.get("deepseek_api_key") or "")
    merged["web_search"] = ws


def _ensure_image_gen_defaults(merged: dict) -> None:
    ig = merged.get("image_gen")
    if not isinstance(ig, dict):
        merged["image_gen"] = json.loads(json.dumps(DEFAULT_CONFIG["image_gen"]))
        return
    for k, v in DEFAULT_CONFIG["image_gen"].items():
        if k != "async":
            ig.setdefault(k, v)
    a = ig.get("async")
    if not isinstance(a, dict):
        a = {}
    for k, v in DEFAULT_CONFIG["image_gen"]["async"].items():
        a.setdefault(k, v)
    try:
        a["poll_interval_s"] = max(0.0, float(a.get("poll_interval_s")))
    except (TypeError, ValueError):
        a["poll_interval_s"] = DEFAULT_CONFIG["image_gen"]["async"]["poll_interval_s"]
    try:
        a["timeout_s"] = max(1.0, float(a.get("timeout_s")))
    except (TypeError, ValueError):
        a["timeout_s"] = DEFAULT_CONFIG["image_gen"]["async"]["timeout_s"]
    ig["async"] = a
    if ig.get("source") not in ("custom", "role_provider"):
        ig["source"] = "custom"
    if ig.get("mode") not in ("sync", "async"):
        ig["mode"] = "sync"
    if ig.get("quality") not in ("", "hd", "standard"):
        ig["quality"] = ""
    if ig.get("watermark") not in (None, True, False):
        ig["watermark"] = None
    for k in ("provider_id", "base_url", "api_key", "model", "size"):
        ig[k] = str(ig.get(k) or "").strip()
    merged["image_gen"] = ig


def _ensure_video_gen_defaults(merged: dict) -> None:
    vg = merged.get("video_gen")
    if not isinstance(vg, dict):
        merged["video_gen"] = json.loads(json.dumps(DEFAULT_CONFIG["video_gen"]))
        return
    for k, v in DEFAULT_CONFIG["video_gen"].items():
        if k != "async":
            vg.setdefault(k, v)
    a = vg.get("async")
    if not isinstance(a, dict):
        a = {}
    for k, v in DEFAULT_CONFIG["video_gen"]["async"].items():
        a.setdefault(k, v)
    try:
        a["poll_interval_s"] = max(0.0, float(a.get("poll_interval_s")))
    except (TypeError, ValueError):
        a["poll_interval_s"] = DEFAULT_CONFIG["video_gen"]["async"]["poll_interval_s"]
    try:
        a["timeout_s"] = max(1.0, float(a.get("timeout_s")))
    except (TypeError, ValueError):
        a["timeout_s"] = DEFAULT_CONFIG["video_gen"]["async"]["timeout_s"]
    vg["async"] = a
    if vg.get("quality") not in ("", "speed", "quality"):
        vg["quality"] = ""
    vg.pop("watermark", None)
    if not isinstance(vg.get("with_audio"), bool):
        vg["with_audio"] = False
    for k, allowed in (("duration", tuple(range(3, 46))), ("fps", (30, 60))):
        try:
            v = int(vg.get(k))
        except (TypeError, ValueError):
            v = DEFAULT_CONFIG["video_gen"][k]
        vg[k] = v if v in allowed else DEFAULT_CONFIG["video_gen"][k]
    _proto = str(vg.get("protocol") or "").strip().lower()
    vg["protocol"] = _proto if _proto in ("zhipu", "ark", "kling") else DEFAULT_CONFIG["video_gen"]["protocol"]
    for k in ("provider_id", "base_url", "api_key", "model", "size"):
        vg[k] = str(vg.get(k) or "").strip()
    merged["video_gen"] = vg


def _clamp_int(value, default: int, lo: int, hi: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _norm_db_connection(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    cid = str(raw.get("id") or "").strip()
    if not cid:
        return None
    ctype = str(raw.get("type") or "").strip().lower() or "mysql"
    db_defaults = DEFAULT_CONFIG["databases"]
    return {
        "id": cid,
        "name": str(raw.get("name") or "").strip() or cid,
        "type": ctype,
        "host": str(raw.get("host") or "").strip() or "127.0.0.1",
        "port": _clamp_int(raw.get("port"), DB_DEFAULT_PORTS.get(ctype, 0), 1, 65535),
        "user": str(raw.get("user") or "").strip(),
        "password": str(raw.get("password") or ""),
        "database": str(raw.get("database") or "").strip(),
        "charset": str(raw.get("charset") or "").strip() or "utf8mb4",
        "readonly": raw.get("readonly") is not False,
        "enabled": raw.get("enabled") is not False,
        "max_rows": _clamp_int(raw.get("max_rows"), db_defaults["max_rows"], 1, 5000),
        "timeout_s": _clamp_int(raw.get("timeout_s"), db_defaults["timeout_s"], 1, 300),
    }


def _ensure_databases_defaults(merged: dict) -> None:
    db = merged.get("databases")
    if not isinstance(db, dict):
        db = {}
    db_defaults = DEFAULT_CONFIG["databases"]
    db["max_rows"] = _clamp_int(db.get("max_rows"), db_defaults["max_rows"], 1, 5000)
    db["timeout_s"] = _clamp_int(db.get("timeout_s"), db_defaults["timeout_s"], 1, 300)
    raw_conns = db.get("connections")
    conns: list = []
    seen: set = set()
    for raw in raw_conns if isinstance(raw_conns, list) else []:
        conn = _norm_db_connection(raw)
        if conn is None or conn["id"] in seen:
            continue
        seen.add(conn["id"])
        conns.append(conn)
    db["connections"] = conns
    merged["databases"] = db


def _ensure_context_defaults(merged: dict) -> None:
    """对已有 config.json 的 context 段补齐缺失键（不覆盖用户已改的值）。

    load_config 的 merged.update(cfg) 是浅合并：磁盘上有 context 段即整体替换默认段，
    因此旧配置缺新增默认键时必须在此补，否则新默认值永远不生效。
    """
    ctx = merged.get("context")
    if not isinstance(ctx, dict):
        merged["context"] = json.loads(json.dumps(DEFAULT_CONFIG["context"]))
        return
    for k, v in DEFAULT_CONFIG["context"].items():
        if k != "doc":
            ctx.setdefault(k, v)
            continue
        if not isinstance(ctx.get("doc"), dict):
            ctx["doc"] = json.loads(json.dumps(v))
            continue
        for dk, dv in v.items():
            ctx["doc"].setdefault(dk, dv)


def _ensure_mcp_defaults(merged: dict) -> None:
    raw = merged.get("mcp_servers")
    if not isinstance(raw, list):
        merged["mcp_servers"] = []
        return
    servers: list = []
    seen: set = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("id") or "").strip()
        if not sid or sid in seen:
            continue
        seen.add(sid)
        servers.append(item)
    merged["mcp_servers"] = servers


def _load_json_with_backup(path: str) -> dict | None:
    """读 JSON 配置；损坏时回退 .bak 备份，再不行返回 None（S-7：不抛异常）。

    此前 json.load 无 try——断电/手动编辑导致 config.json 损坏时，
    每条 WS 消息的 load_config() 抛异常 → 整轮 chat_fsm 失败、REST 500。
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError, ValueError) as e:
        logger.warning("配置文件损坏: %s（%s），尝试 .bak 备份", path, e)
        bak = path + ".bak"
        try:
            with open(bak, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            logger.warning("配置备份也不可用，将回退默认配置: %s", bak)
            return None







_config_cache_lock = threading.Lock()
_config_cache: dict | None = None
_config_cache_mtime: float | None = None
_config_cache_path: str | None = None  


def _read_config_raw() -> dict | None:
    """读磁盘原始配置（损坏回退 .bak），mtime 变化时自动失效重读。"""
    global _config_cache, _config_cache_mtime, _config_cache_path
    try:
        mtime = os.path.getmtime(get_config_file())
    except OSError:
        mtime = None
    with _config_cache_lock:
        if (
            _config_cache is not None
            and _config_cache_mtime == mtime
            and _config_cache_path == get_config_file()  
        ):
            
            
            return json.loads(json.dumps(_config_cache))
        cfg = _load_json_with_backup(get_config_file())
        if cfg is None:
            return None
        _config_cache = cfg
        _config_cache_mtime = mtime
        _config_cache_path = get_config_file()
        return cfg


def _invalidate_config_cache(cfg: dict) -> None:
    """保存成功后更新缓存（写时失效 + 同步新内容）。"""
    global _config_cache, _config_cache_mtime, _config_cache_path
    try:
        with _config_cache_lock:
            _config_cache = json.loads(json.dumps(cfg))
            _config_cache_mtime = os.path.getmtime(get_config_file())
            _config_cache_path = get_config_file()
    except Exception:
        _config_cache = None
        _config_cache_mtime = None
        _config_cache_path = None


def load_config() -> dict:
    ensure_dirs()
    if not os.path.exists(get_config_file()):
        save_config(json.loads(json.dumps(DEFAULT_CONFIG)))
        return json.loads(json.dumps(DEFAULT_CONFIG))
    cfg = _read_config_raw()
    if cfg is None:
        
        save_config(json.loads(json.dumps(DEFAULT_CONFIG)))
        return json.loads(json.dumps(DEFAULT_CONFIG))
    cfg = _migrate_legacy(cfg)
    merged = json.loads(json.dumps(DEFAULT_CONFIG))
    merged.update(cfg)
    _prefs = cfg.get("preferences") if isinstance(cfg.get("preferences"), dict) else {}
    merged["preferences"] = {**(DEFAULT_CONFIG.get("preferences") or {}), **_prefs}
    
    _ensure_builtin_providers(merged)
    
    _prune_removed_builtin_providers(merged)
    _ensure_reasoning_mapping_defaults(merged)
    _ensure_role_chinese_think_defaults(merged)
    
    _ensure_llm_fuse_defaults(merged)
    _ensure_llm_retry_defaults(merged)
    _ensure_web_search_defaults(merged)
    _ensure_image_gen_defaults(merged)
    _ensure_video_gen_defaults(merged)
    _ensure_databases_defaults(merged)
    _ensure_context_defaults(merged)
    _ensure_mcp_defaults(merged)
    return merged


def save_config(cfg: dict):
    ensure_dirs()
    with _save_lock:
        
        _prune_removed_builtin_providers(cfg)
        
        
        tmp = f"{get_config_file()}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, get_config_file())
            
            try:
                import shutil
                shutil.copyfile(get_config_file(), get_config_file() + ".bak")
            except OSError:
                pass
            
            _invalidate_config_cache(cfg)
        finally:
            
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass


def get_local_token() -> str:
    """读取（不存在则生成）本机 API 访问 token。

    Electron 主进程启动后读取该文件，经 webRequest 给所有发往
    127.0.0.1:8765 的请求注入 X-Local-Token 头；后端校验。浏览器中的
    恶意网页无法读取本文件，拿不到 token，跨站请求被 403 拒绝。
    文件缺失/损坏时自动重建（同一 token 生命周期内保持一致即可）。
    评审修复：进程内缓存（token 生命周期内固定），避免每请求读盘 IO。
    """
    global _local_token_cache
    if _local_token_cache:
        return _local_token_cache
    with _local_token_lock:
        if _local_token_cache:
            return _local_token_cache
        try:
            with open(get_local_token_file(), "r", encoding="utf-8") as f:
                tok = f.read().strip()
                if tok:
                    _local_token_cache = tok
                    return tok
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning("读取 local_token 失败，将重建", exc_info=True)
        tok = secrets.token_hex(32)
        try:
            ensure_dirs()
            with open(get_local_token_file(), "w", encoding="utf-8") as f:
                f.write(tok)
            _local_token_cache = tok
        except OSError:
            logger.warning("写入 local_token 失败", exc_info=True)
        return tok
