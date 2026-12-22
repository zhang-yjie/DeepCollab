"""orchestration/checkpoint.py — 循环检查点与崩溃恢复（7.5-5，§4.6/§12#34-#36）。

数据结构（<data_dir>/checkpoints/）：
- <conv_id>.meta.A.json / .meta.B.json  双缓冲 last-good（原子写 tmp+rename，写 A 成功再写 B）
- <conv_id>.journal.jsonl               追加写（仅本 turn 的 LLM 轮 + 工具结果）

恢复流程（新 turn / 应用启动）：读 meta status==running 且未超龄 →
校验 journal（逐行 JSON，损坏截断丢弃，degraded 标注）→ 重建上下文（历史库 + journal 回放）→
token 成本续计 → emit pipeline_recovered → in_flight 工具重发（复用同一 tool_call_id，
配合 role_runner 幂等去重 §6.3）。

turn 结束：journal 归档（并入历史库后删除），meta.status 置 done/abort；
可续跑中断（RESUMABLE_ABORT_REASONS）置 interrupted 并保留 journal，
供同进程自动续跑与重启后跨进程续跑回放。
"""

import hashlib
import json
import logging
import os
import time
from typing import Optional

logger = logging.getLogger(__name__)


DEFAULT_CHECKPOINT_CONFIG = {
    "enabled": True,
    "auto_resume": True,
    "auto_resume_max": 3,
    "max_age_hours": 24,
    "journal_max_bytes": 1048576,
    "journal_replay_max_entries": 60,
}


RESUMABLE_STATUSES = ("running", "interrupted")


RESUMABLE_ABORT_REASONS = ("llm_error", "disconnect", "internal_error", "stream_interrupt")


def _ckpt_config(cfg: dict | None) -> dict:
    return {**DEFAULT_CHECKPOINT_CONFIG, **((cfg or {}).get("checkpoint") or {})}


def _align_replay_window(entries: list[dict], limit: int) -> list[dict]:
    """回放窗口按协议单元对齐：首行非 assistant 时向前扩到最近的 assistant 行。

    窗口取尾部 limit 条；截断点可能落在「assistant 声明 tool_calls」与「tool 结果」
    之间——结果行进了窗口、声明行被切掉，回放后即悬空 tool_call_id，
    发送前校验（role_runner.validate_tool_message_pairs）直接判协议异常。
    向前扩到声明行即恢复完整协议单元，代价只是窗口多几条。
    """
    if limit <= 0 or len(entries) <= limit:
        return list(entries)
    start = len(entries) - limit
    while start > 0 and entries[start].get("role") != "assistant":
        start -= 1
    return entries[start:]


class CheckpointManager:
    """单会话检查点读写。构造轻量（不落盘）；写操作按需触发。

    data_dir 为空（无工作区上下文，如纯测试/无状态环境）时所有写为 no-op、
    pending_recovery 返回 None——防止检查点文件落到 CWD（仓库根）。
    """

    def __init__(self, data_dir: str, conv_id: str, config: dict | None = None):
        self.data_dir = data_dir or ""
        self.base_dir = os.path.join(self.data_dir, "checkpoints") if self.data_dir else ""
        self.conv_id = conv_id
        self.cfg = _ckpt_config(config)
        self.meta_paths = [
            os.path.join(self.base_dir, f"{conv_id}.meta.A.json"),
            os.path.join(self.base_dir, f"{conv_id}.meta.B.json"),
        ] if self.base_dir else []
        self.journal_path = os.path.join(self.base_dir, f"{conv_id}.journal.jsonl") if self.base_dir else ""

    def _usable(self) -> bool:
        return bool(self.base_dir)

    

    def write_meta(self, meta: dict) -> None:
        """原子写 meta（双缓冲 last-good：先 A 后 B，防半写）。"""
        if not self._usable() or not self.cfg.get("enabled", True):
            return
        os.makedirs(self.base_dir, exist_ok=True)
        meta["written_at"] = time.time()
        payload = json.dumps(meta, ensure_ascii=False, indent=1)
        for path in self.meta_paths:
            tmp = f"{path}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(payload)
            try:
                os.replace(tmp, path)
            except OSError:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    def read_meta(self) -> Optional[dict]:
        """读有效 meta：A 优先，损坏/缺失读 B；都无效返回 None。"""
        for path in self.meta_paths:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and data.get("conv_id") == self.conv_id:
                    return data
            except (OSError, ValueError):
                continue
        return None

    

    def append_journal(self, entry: dict) -> None:
        """追加写 journal 一行（assistant 或 tool 轮）。超限强制归档（置 meta 终止）。"""
        if not self._usable() or not self.cfg.get("enabled", True):
            return
        os.makedirs(self.base_dir, exist_ok=True)
        entry = dict(entry)
        entry.setdefault("ts", time.time())
        seq = int(entry.get("seq", 0))
        line = json.dumps(entry, ensure_ascii=False)
        with open(self.journal_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
        try:
            if os.path.getsize(self.journal_path) > int(self.cfg.get("journal_max_bytes", 1048576)):
                logger.warning("checkpoint: conv=%s journal 超限 → 强制归档", self.conv_id)
                meta = self.read_meta() or {"conv_id": self.conv_id, "status": "running"}
                meta["status"] = "done"
                meta["recovery_reason"] = "journal_overflow"
                self.write_meta(meta)
        except OSError:
            pass
        
        meta = self.read_meta() or {"conv_id": self.conv_id, "status": "running", "seq": 0}
        meta["seq"] = max(int(meta.get("seq", 0)), seq)
        meta["digest"] = self._digest()
        meta["turn"] = meta.get("turn", 0)
        meta["mode"] = meta.get("mode")
        meta["status"] = meta.get("status", "running")
        meta["token_total"] = meta.get("token_total", 0)
        self.write_meta(meta)

    def _digest(self) -> str:
        try:
            with open(self.journal_path, "rb") as f:
                return hashlib.sha256(f.read()).hexdigest()
        except OSError:
            return ""

    def read_journal(self) -> list[dict]:
        """读 journal（逐行解析；损坏行截断丢弃）。返回有序 entry 列表。"""
        entries: list[dict] = []
        try:
            with open(self.journal_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entries.append(json.loads(line))
                    except ValueError:
                        logger.warning("checkpoint: conv=%s journal 损坏行截断", self.conv_id)
                        break
        except OSError:
            pass
        return entries

    

    def pending_recovery(self, now: float | None = None) -> Optional[dict]:
        """检查是否有可恢复的未完成 turn。

        返回恢复信息 dict（供重建上下文）或 None：
        {entries, token_total, in_flight, in_flight_list, degraded, meta}
        - entries: journal 消息（assistant/tool 原样回放）
        - token_total: 成本续计
        - in_flight: journal 尾部第一个未完成工具调用 {tool, tool_call_id}
          （兼容展示/事件字段；P1-1 重发请用 in_flight_list）
        - in_flight_list: 全部未完成工具调用 [{tool, tool_call_id, arguments}]
          ——assistant 已声明（含 write-ahead pending 声明）但无结果回填者。
          恢复流程据此重发（复用同一 tool_call_id，配合幂等 map 0 重执行）。
          仅收集 journal 尾部连续未完成段（更早轮次的工具若缺结果视为已归档，
          不重发——防旧轮工具被反复重发）。
        - degraded: journal 损坏/丢失时 True（历史库兜底重建）
        """
        if not self._usable() or not self.cfg.get("enabled", True):
            return None
        meta = self.read_meta()
        if meta is None or meta.get("status") not in RESUMABLE_STATUSES:
            return None
        now = now if now is not None else time.time()
        written = float(meta.get("written_at") or 0)
        max_age = float(self.cfg.get("max_age_hours", 24)) * 3600
        if written and now - written > max_age:
            logger.info("checkpoint: conv=%s 检查点超龄，放弃恢复", self.conv_id)
            return None

        entries = self.read_journal()
        try:
            replay_limit = int(self.cfg.get("journal_replay_max_entries", 60) or 0)
        except (TypeError, ValueError):
            replay_limit = 60
        replay_entries = _align_replay_window(entries, replay_limit)
        entries_truncated = len(replay_entries) < len(entries)
        if replay_limit > 0 and len(replay_entries) > replay_limit:
            logger.info(
                "checkpoint: conv=%s 回放窗口向前对齐协议单元 %d → %d 条",
                self.conv_id, replay_limit, len(replay_entries),
            )
        digest = self._digest()
        degraded = bool(entries) and bool(digest) and meta.get("digest") != digest
        if degraded:
            logger.warning("checkpoint: conv=%s journal digest 不一致 → degraded（历史库兜底）", self.conv_id)

        
        
        
        in_flight = {"tool": None, "tool_call_id": None}
        in_flight_list: list[dict] = []
        done_ids = {
            e.get("tool_call_id") for e in entries
            if e.get("role") == "tool" and e.get("status") != "pending" and e.get("content")
        }
        for e in reversed(entries):
            if e.get("role") == "assistant" and e.get("tool_calls"):
                for tc in e["tool_calls"]:
                    if tc.get("id") and tc["id"] not in done_ids:
                        in_flight = {
                            "tool": (tc.get("function") or {}).get("name"),
                            "tool_call_id": tc["id"],
                            "arguments": (tc.get("function") or {}).get("arguments"),
                            "started_at": tc.get("started_at") or e.get("ts"),
                        }
                        in_flight_list.append(in_flight)
                if in_flight["tool_call_id"]:
                    break
        return {
            "entries": replay_entries,
            "entries_truncated": entries_truncated,
            "token_total": int(meta.get("token_total", 0) or 0),
            "in_flight": in_flight,
            "in_flight_list": in_flight_list,
            "degraded": degraded,
            "status": meta.get("status"),
            "interrupt_reason": meta.get("recovery_reason"),
            "meta": meta,
        }

    

    def mark_started(self, turn: int, mode: str, token_total: int) -> None:
        """turn 开始：置 running + 重置 journal（上一轮已归档）。"""
        if not self._usable() or not self.cfg.get("enabled", True):
            return
        os.makedirs(self.base_dir, exist_ok=True)
        if os.path.exists(self.journal_path):
            try:
                os.remove(self.journal_path)
            except OSError:
                pass
        self.write_meta({
            "conv_id": self.conv_id, "turn": turn, "mode": mode,
            "status": "running", "recovered": False, "recovery_reason": None,
            "in_flight": {"tool": None, "tool_call_id": None},
            "token_total": token_total, "digest": "", "seq": 0,
        })

    def mark_recovered(self, recovery: dict, reason: str) -> None:
        """恢复后回写 meta（recovered=True + reason）。"""
        meta = self.read_meta() or {"conv_id": self.conv_id}
        meta["recovered"] = True
        meta["recovery_reason"] = reason
        meta["status"] = "running"
        self.write_meta(meta)

    def finish(self, status: str, reason: Optional[str] = None, keep_journal: bool = False) -> None:
        """turn 结束：归档 journal（删除；keep_journal=True 保留供续跑）→ meta 置终态。"""
        if not self._usable() or not self.cfg.get("enabled", True):
            return
        if not keep_journal:
            try:
                if os.path.exists(self.journal_path):
                    os.remove(self.journal_path)
            except OSError:
                pass
        meta = self.read_meta()
        if meta is None:
            return
        meta["status"] = status  
        if reason:
            meta["recovery_reason"] = reason
        meta["journal_kept"] = bool(keep_journal)
        if not keep_journal:
            meta["journal_archived_at"] = time.time()
        self.write_meta(meta)

    def clear(self) -> None:
        """彻底删除检查点（会话删除时）。"""
        for path in self.meta_paths + [self.journal_path]:
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass
