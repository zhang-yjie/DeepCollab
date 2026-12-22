"""orchestration/state.py — Deep Collab §9.1 PipelineState（模式记录 + 锚点通道数据源）。

迭代 1（M1 骨架）：废弃 deep-agent 的 23 态 BState 硬控（§4.3 关键差异），保留：
- `mode`：v3.85 固定 solo——字段保留仅作「会话已初始化」标记（值恒 "solo"），
  无 solo/plan/collab/explore 之分，前端模式徽标已移除
- `need_split` / `plan_list` / `active_role`
- `gate`：用户 gate（wait_confirm / wait_user）——编排层唯一"等用户输入"的点

state 字段按设计说明书 §9.1 落盘（stage_* / review_* 等为后续迭代预留占位，
迭代 1 只消费 mode/need_split/plan_list/active_role/gate 与成本、生命周期字段）。
"""

from dataclasses import MISSING, dataclass, field, fields
from enum import Enum
import json
import sqlite3
from typing import Optional




class Gate(str, Enum):
    WAIT_CONFIRM = "wait_confirm"   
    WAIT_USER    = "wait_user"      




ALL_ROLES = ["main", "expert", "worker", "subtask", "inspector"]


def _empty_cost_by_role() -> dict:
    return {r: 0.0 for r in ALL_ROLES}


def _empty_tokens_by_role() -> dict:
    return {r: 0 for r in ALL_ROLES}

















_FIELD_SPECS = (
    ("conv_id",              "conv_id",                "raw"),
    ("mode",                 "mode",                   "raw"),
    ("gate",                 "gate",                   "raw"),
    ("confirm_kind",         "confirm_kind",           "raw",       "plan"),
    ("need_split",           "need_split",             "bool"),
    ("plan_list",            "plan_list",              "json",      []),
    ("requirement",          "requirement",            "raw",       ""),
    ("test_list",            "test_list",              "json",      []),
    ("test_results",         "test_results",           "json",      []),
    ("test_loop_count",      "test_loop_count",        "int"),
    ("requirement_confirm",  "requirement_confirm",    "json_null"),
    ("plan_review_verdicts", "plan_review_verdicts",   "json",      []),
    ("deliver_review_verdicts", "deliver_review_verdict", "verdicts"),
    ("review_counter",       "review_counter",         "json",      {}),
    ("deliverables",         "deliverables",           "json",      []),
    ("active_role",          "active_role",            "raw",       "main"),
    ("role_locked",          "role_locked",            "bool",      False, "opt"),
    ("collaborators",        "collaborators",          "json",      ["main"]),
    ("cost_by_role",         "cost_by_role",           "cost_roles"),
    ("cost_total",           "cost_total",             "float"),
    ("cost_budget",          "cost_budget",            "float_null"),
    ("tokens_by_role",       "tokens_by_role",         "token_roles"),
    ("cost_budget_source",   "cost_budget_source",     "raw"),
    ("budget_overridden",    "budget_overridden",      "bool"),
    ("budget_notice_sent",   "budget_notice_sent",     "bool"),
    ("cache_hit_total",      "cache_hit_total",        "int",      0, "opt"),
    ("cache_miss_total",     "cache_miss_total",       "int",      0, "opt"),
    ("anchor_stats",         "anchor_stats",           "json",      {}),
    ("idempotency_map",      "idempotency_map",        "json",      {}),
    ("started_at",           "started_at",             "raw_passthrough"),
    ("stop_requested",       "stop_requested",         "bool"),
    ("stop_reason",          "stop_reason",            "raw"),
    ("abort_reason",         "abort_reason",           "raw"),
    ("last_handoff",         "last_handoff",           "raw",       ""),
    ("turn_done",            "turn_done",              "bool",      False, "opt"),
    ("requirement_confirmed", "requirement_confirmed", "bool",      False, "opt"),
    
    
)





_TURN_RESET_FIELDS = frozenset({
    "turn_done", "requirement_confirmed", "gate", "confirm_kind", "need_split",
    "test_list", "test_results", "test_loop_count",
    "plan_review_verdicts", "deliver_review_verdicts",
    "review_counter", "deliverables", "idempotency_map",
    "stop_requested", "stop_reason", "abort_reason", "last_handoff",
    "revision_prompt", "memory_proposal_prompt", "memory_proposal_suppressed",
    
    
})


def _load_json(raw, default):
    if isinstance(raw, str) and raw:
        try:
            return json.loads(raw)
        except Exception:
            return default
    return raw if raw is not None else default


def _load_json_null(raw):
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:
            return None
    return raw


def _load_verdicts(raw):
    """兼容旧单值 dict（迭代 3 及以前）与新版 list 记录。"""
    val = _load_json_null(raw)
    if isinstance(val, list):
        return val
    return [val] if val else []


def _load_bool(raw) -> bool:
    return bool(raw) if raw is not None else False




@dataclass
class PipelineState:
    """单次编排会话的完整运行时状态。持久化到 pipeline_state 表（§9.1）。"""

    conv_id: str

    
    mode: Optional[str] = None                
    
    
    
    
    turn_done: bool = False
    
    
    
    requirement_confirmed: bool = False
    gate: Optional[str] = None                
    confirm_kind: str = "plan"                
    need_split: bool = False                  
    plan_list: list = field(default_factory=list)          
    requirement: str = ""                                
    
    
    
    test_list: list = field(default_factory=list)          
    test_results: list = field(default_factory=list)       
    test_loop_count: int = 0                               
    requirement_confirm: Optional[dict] = None             
    plan_review_verdicts: list = field(default_factory=list)   
    deliver_review_verdicts: list = field(default_factory=list)   
    review_counter: dict = field(default_factory=dict)     
    deliverables: list = field(default_factory=list)       
    active_role: str = "main"                 
    role_locked: bool = False                 
    collaborators: list = field(default_factory=lambda: ["main"])   

    
    anchor_stats: dict = field(default_factory=dict)       

    
    
    
    idempotency_map: dict = field(default_factory=dict)

    
    cost_by_role: dict = field(default_factory=_empty_cost_by_role)
    cost_total: float = 0.0
    cost_budget: Optional[float] = None       
    tokens_by_role: dict = field(default_factory=_empty_tokens_by_role)

    
    cost_budget_source: Optional[str] = None  
    budget_overridden: bool = False           
    budget_notice_sent: bool = False          

    
    
    
    cache_hit_total: int = 0
    cache_miss_total: int = 0

    
    started_at: int = 0
    stop_requested: bool = False
    stop_reason: Optional[str] = None         
    abort_reason: Optional[str] = None        
    last_handoff: str = ""
    revision_prompt: str = ""                 
                                              
                                              
    memory_proposal_prompt: str = ""          
                                              
                                              
    memory_proposal_suppressed: bool = False  
                                              

    
    
    
    

    

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "PipelineState":
        """从 SQLite 行还原 PipelineState（P0-2 表驱动，_FIELD_SPECS）。"""
        kwargs: dict = {}
        keys = row.keys()
        for spec in _FIELD_SPECS:
            name, col, kind = spec[0], spec[1], spec[2]
            default = spec[3] if len(spec) > 3 else None
            if "opt" in spec and col not in keys:
                kwargs[name] = default
                continue
            raw = row[col]
            if kind == "raw_passthrough":
                kwargs[name] = raw
            elif kind == "raw":
                kwargs[name] = raw if raw else default
            elif kind == "bool":
                kwargs[name] = _load_bool(raw)
            elif kind == "int":
                kwargs[name] = int(raw or 0)
            elif kind == "float":
                kwargs[name] = float(raw) if raw is not None else 0.0
            elif kind == "float_null":
                kwargs[name] = float(raw) if raw is not None else None
            elif kind == "int_null":
                kwargs[name] = int(raw) if raw is not None else None
            elif kind == "json":
                kwargs[name] = _load_json(raw, default)
            elif kind == "json_null":
                kwargs[name] = _load_json_null(raw)
            elif kind == "verdicts":
                kwargs[name] = _load_verdicts(raw)
            elif kind == "cost_roles":
                kwargs[name] = {**{r: 0.0 for r in ALL_ROLES}, **(_load_json(raw, {}) or {})}
            elif kind == "token_roles":
                kwargs[name] = {**{r: 0 for r in ALL_ROLES}, **(_load_json(raw, {}) or {})}
        return cls(**kwargs)

    def to_row(self) -> tuple:
        """转为 SQLite INSERT/UPDATE 的列值元组（P0-2 表驱动，顺序与 _FIELD_SPECS 一致）。"""
        out = []
        for spec in _FIELD_SPECS:
            name, _col, kind = spec[0], spec[1], spec[2]
            value = getattr(self, name)
            if kind == "raw":
                out.append(value)
            elif kind == "raw_passthrough":
                
                
                
                out.append(value)
            elif kind == "bool":
                out.append(1 if value else 0)
            elif kind in ("int", "float", "int_null", "float_null"):
                out.append(value)
            elif kind == "json_null":
                out.append(json.dumps(value, ensure_ascii=False) if value is not None else None)
            else:  
                out.append(json.dumps(value, ensure_ascii=False))
        return tuple(out)

    def to_dict(self) -> dict:
        """转为前端可消费的字典（用于 WebSocket 事件）。"""
        return {
            "conv_id":        self.conv_id,
            "mode":           self.mode,
            "gate":           self.gate,
            "confirm_kind":   self.confirm_kind,
            "need_split":     self.need_split,
            "active_role":    self.active_role,
            "role_locked":    self.role_locked,
            "collaborators":  self.collaborators,
            "plan_list":      self.plan_list,
            "test_list":      self.test_list,
            "cost_total":     self.cost_total,
            "cost_budget":    self.cost_budget,
            "budget_source":  self.cost_budget_source,
            "stop_requested": self.stop_requested,
            "stop_reason":    self.stop_reason,
            "abort_reason":   self.abort_reason,
        }

    def reset_for_new_turn(self) -> None:
        """新一轮编排开始前的状态重置（P0-2 表驱动：_TURN_RESET_FIELDS 恢复 dataclass 默认值）。

        v3.26 修订：会话级模式锁定——mode 首次判档后与会话绑定，直到用户重置。
        轮级执行态字段（_TURN_RESET_FIELDS）恢复默认；会话级语义字段保留
        （mode / active_role / conv_id / stage_* / cost_* / tokens_by_role /
        anchor_stats / started_at）。
        """
        for f in fields(self):
            if f.name in _TURN_RESET_FIELDS:
                if f.default_factory is not MISSING:
                    setattr(self, f.name, f.default_factory())
                else:
                    setattr(self, f.name, f.default)




def compute_collaborators(active_role: Optional[str], mode: Optional[str]) -> list[str]:
    """依 §15.5 计算协作对象列表。

    solo 模式恒为 [main]；其余模式按 active_role 展开（迭代 1 仅 main，
    专家/牛马/临时工/评审员在迭代 2/3 接入委派通道后参与协作）。

    12 号设计 §12.1 已知偏差修复（2026-08）：solo 不代表不能委派——solo 是
    "不强制走计划流程"，主导角色仍按能力图委派（大哥 solo 内委派专家/牛马时
    active_role 会变为对应角色）。此前 solo 恒返回 [main]，委派后前端协作
    列表/角色高亮与真实状态不一致（事件侧已由 v3.33 用 state.collaborators
    绕过，此处对齐函数本身）。
    """
    base = ["main"]
    if active_role not in ("", "main", None) and active_role not in base:
        base.append(active_role)
    return base
