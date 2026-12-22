"""backend/metrics.py — 差距 4（评审记录 02 §四-4）：轻量可观测性指标。

不引 OTel/prometheus 客户端（保持零重依赖）：进程内原子计数器 + 统一
Prometheus 文本格式渲染（/api/metrics 端点消费，可被 Prometheus/轻量抓取）。

指标分类（对应评审建议①②）：
- 编排埋点：事件计数（按 type）、模式分布（mode_decided）、护栏命中
  （guard_reject / budget_exceed / repeat_guard / token_fuse / depth_reject）；
- 成本/耗时：LLM 调用计数与耗时累计、token 累计、成本估算累计（元）；
- 告警计数器：budget_warn / budget_exceed / llm_error / tool_error /
  disconnect——前端/外部抓取方按阈值告警（本模块只计数不主动推送，
  保持与「指标面板」的边界：数据在，消费方自取）。

线程安全：全部走 threading.Lock 保护 dict（GIL 下计数开销可忽略）。
"""

import json
import logging
import os
import threading
import time
from collections import deque as _deque

logger = logging.getLogger(__name__)

_lock = threading.Lock()


_event_counts: dict[str, int] = {}


_mode_counts: dict[str, int] = {}


_guard_counts: dict[str, int] = {}


_llm_calls = 0
_llm_errors = 0
_llm_total_ms = 0.0
_llm_prompt_tokens = 0
_llm_completion_tokens = 0
_llm_max_prompt_tokens = 0
_llm_max_completion_tokens = 0
_llm_max_records = _deque(maxlen=64)
_max_rollbacks = 0


_cost_total_yuan = 0.0


_budget_warns = 0
_budget_exceeds = 0
_disconnects = 0




_token_rate_window_s = 60.0
_token_rate_max_tokens = 200_000
_token_rate_samples = _deque()
_rate_spikes = 0


def configure_token_rate(window_s: float | None = None, max_tokens: float | None = None) -> None:
    """配置速率检测参数（main.py startup 调用，幂等；非法值忽略）。"""
    global _token_rate_window_s, _token_rate_max_tokens
    try:
        if window_s is not None and float(window_s) > 0:
            _token_rate_window_s = float(window_s)
    except (TypeError, ValueError):
        pass
    try:
        if max_tokens is not None and float(max_tokens) > 0:
            _token_rate_max_tokens = float(max_tokens)
    except (TypeError, ValueError):
        pass


def count_rate_spike() -> None:
    global _rate_spikes
    with _lock:
        _rate_spikes += 1


def _check_token_rate(now: float, total_tokens: int) -> None:
    """滑动窗口突增检测（record_llm 锁内调用）。触发后清窗口防持续计数。"""
    global _rate_spikes
    if total_tokens <= 0:
        return
    _token_rate_samples.append((now, total_tokens))
    while _token_rate_samples and now - _token_rate_samples[0][0] > _token_rate_window_s:
        _token_rate_samples.popleft()
    if sum(s[1] for s in _token_rate_samples) > _token_rate_max_tokens:
        _rate_spikes += 1
        _token_rate_samples.clear()  



_histograms: dict[str, list[float]] = {}
_HISTOGRAM_BUCKETS_MS = (100, 500, 1000, 2000, 5000, 10000, 30000, 60000, 120000, 300000)
_HISTOGRAM_MAX_SAMPLES = 10000  




def record_histogram(name: str, value_ms: float | None) -> None:
    """记录一个耗时样本（毫秒）。None/非法值忽略（不崩）。"""
    if value_ms is None:
        return
    try:
        v = float(value_ms)
    except (TypeError, ValueError):
        return
    if v < 0:
        return
    with _lock:
        bucket = _histograms.setdefault(name, [])
        bucket.append(v)
        if len(bucket) > _HISTOGRAM_MAX_SAMPLES:
            del bucket[: len(bucket) - _HISTOGRAM_MAX_SAMPLES]  


def record_first_token_latency(ms: float | None) -> None:
    """首 token 延迟（LLM 调用→首个 reasoning/content 事件）。"""
    record_histogram("first_token_latency", ms)


def record_first_feedback_latency(ms: float | None) -> None:
    """首反馈延迟（turn 开始→首个反馈 token，端到端反馈速度）。"""
    record_histogram("first_feedback_latency", ms)


def record_task_duration(ms: float | None) -> None:
    """任务（turn）耗时（step 循环开始→done）。"""
    record_histogram("task_duration", ms)


def record_llm_latency(ms: float | None) -> None:
    """LLM 单次调用总耗时（trace 装饰器侧聚合，补 record_llm 未传 elapsed_ms 的缺口）。"""
    record_histogram("llm_latency", ms)


def histogram_quantiles(name: str) -> dict | None:
    """单指标统计：{count, sum_ms, p50_ms, p90_ms, p99_ms}；无样本返回 None。"""
    with _lock:
        samples = sorted(_histograms.get(name) or [])
    if not samples:
        return None

    def _q(p: float) -> float:
        if not samples:
            return 0.0
        idx = min(len(samples) - 1, max(0, int(round(p * (len(samples) - 1)))))
        return round(samples[idx], 1)

    return {
        "count": len(samples),
        "sum_ms": round(sum(samples), 1),
        "p50_ms": _q(0.50),
        "p90_ms": _q(0.90),
        "p99_ms": _q(0.99),
    }


def render_histograms() -> str:
    """Prometheus 直方图文本（count/sum + le 桶累计计数）。"""
    lines = []
    for name in sorted(_histograms):
        with _lock:
            samples = list(_histograms.get(name) or [])
        lines.append(_fmt_metric(f"dc_{name}_seconds", "耗时直方图（ms，C5）", None, ""))
        lines.append(f"# TYPE dc_{name}_seconds histogram")
        for le in _HISTOGRAM_BUCKETS_MS:
            cum = sum(1 for s in samples if s <= le)
            lines.append(f'dc_{name}_seconds_bucket{{le="{le / 1000:g}"}} {cum}')
        lines.append(f'dc_{name}_seconds_bucket{{le="+Inf"}} {len(samples)}')
        lines.append(f"dc_{name}_seconds_sum {sum(samples) / 1000:.4f}")
        lines.append(f"dc_{name}_seconds_count {len(samples)}")
    return "\n".join(lines)

_started_at = time.time()




def count_event(ev_type: str) -> None:
    """事件计数（emit 旁路；高频 token/reasoning 不计，防计数膨胀）。"""
    if not ev_type or ev_type in ("token", "reasoning", "subtask_token", "subtask_reasoning", "review_token"):
        return
    with _lock:
        _event_counts[ev_type] = _event_counts.get(ev_type, 0) + 1


def count_mode(mode: str) -> None:
    with _lock:
        _mode_counts[mode] = _mode_counts.get(mode, 0) + 1


def count_guard(key: str) -> None:
    """护栏命中（空转守卫/深度拒绝/评审计数/tokens 熔断等）。"""
    with _lock:
        _guard_counts[key] = _guard_counts.get(key, 0) + 1


def record_llm(usage: dict | None, elapsed_ms: float | None = None, error: bool = False) -> None:
    """LLM 调用打点（role_runner record_cost 同源调用点聚合）。"""
    global _llm_calls, _llm_errors, _llm_total_ms, _llm_prompt_tokens, _llm_completion_tokens, _cost_total_yuan
    global _llm_max_prompt_tokens, _llm_max_completion_tokens
    max_broke_record = False
    with _lock:
        _llm_calls += 1
        if error:
            _llm_errors += 1
        if elapsed_ms is not None:
            _llm_total_ms += elapsed_ms
        if usage:
            _llm_prompt_tokens += int(usage.get("prompt_tokens", 0) or 0)
            _llm_completion_tokens += int(usage.get("completion_tokens", 0) or 0)
            p = int(usage.get("prompt_tokens", 0) or 0)
            c = int(usage.get("completion_tokens", 0) or 0)
            if p > _llm_max_prompt_tokens or c > _llm_max_completion_tokens:
                _llm_max_prompt_tokens = max(_llm_max_prompt_tokens, p)
                _llm_max_completion_tokens = max(_llm_max_completion_tokens, c)
                _llm_max_records.append({
                    "ts": round(time.time(), 3),
                    "prompt_tokens": _llm_max_prompt_tokens,
                    "completion_tokens": _llm_max_completion_tokens,
                })
                max_broke_record = True
            
            _check_token_rate(
                time.time(),
                int(usage.get("prompt_tokens", 0) or 0) + int(usage.get("completion_tokens", 0) or 0),
            )
            
            _cost_total_yuan += (
                int(usage.get("prompt_tokens", 0) or 0) / 1_000_000 * 2
                + int(usage.get("completion_tokens", 0) or 0) / 1_000_000 * 8
            )
    if max_broke_record and _persist_enabled:
        _save_llm_max_state()  # 锁外落盘（破纪录频率极低，同步写开销可忽略）


def rollback_llm_max() -> dict:
    global _llm_max_prompt_tokens, _llm_max_completion_tokens, _max_rollbacks
    with _lock:
        result = _rollback_llm_max_locked()
    if _persist_enabled:
        _save_llm_max_state()  # 锁外落盘：回滚必须同步持久化，否则重启后回滚链错位
    return result


def _rollback_llm_max_locked() -> dict:
    """rollback 主体（调用方持锁）；抽出以便落盘在锁外进行。"""
    global _llm_max_prompt_tokens, _llm_max_completion_tokens, _max_rollbacks
    if _llm_max_records:
        _llm_max_records.pop()
    if _llm_max_records:
        last = _llm_max_records[-1]
        _llm_max_prompt_tokens = int(last.get("prompt_tokens", 0) or 0)
        _llm_max_completion_tokens = int(last.get("completion_tokens", 0) or 0)
    else:
        _llm_max_prompt_tokens = 0
        _llm_max_completion_tokens = 0
    _max_rollbacks += 1
    return {
        "prompt_tokens": _llm_max_prompt_tokens,
        "completion_tokens": _llm_max_completion_tokens,
        "records_left": len(_llm_max_records),
    }


# --- 单次峰值持久化（停靠期意见 2026-XX：重启后峰值/回滚链不丢） --------
#
# 范围：仅峰值四元组（max_prompt_tokens / max_completion_tokens /
# max_records 回滚链 / max_rollbacks）——四者通过「峰值回滚」端点联动，
# 必须一起持久化才自洽。累计类计数（调用数/累计 token/成本等）是运行期
# 统计，与 uptime 配对，保持内存态。
# 落盘：数据目录 metrics_state.json，原子写（tmp + fsync + os.replace）；
# 时机：record_llm 破纪录后 / rollback 后（破纪录频率极低，同步写开销可忽略）。
# 启用：main.py startup 调 enable_metrics_persistence()（含启动恢复）。
# 测试安全：默认不启用 → 既有单测零影响；路径每次经 get_data_dir() 现算
# （不缓存），SUPERGUY_DATA_DIR 隔离即生效。
_STATE_FILE = "metrics_state.json"
_LLM_MAX_RECORDS_CAP = 64
_persist_enabled = False


def _state_path() -> str | None:
    """metrics_state.json 路径（惰性 import 防耦合；env 每次现读，测试隔离生效）。"""
    try:
        from backend.config import get_data_dir

        return os.path.join(get_data_dir(), _STATE_FILE)
    except Exception:
        return None


def _save_llm_max_state() -> None:
    """把峰值四元组原子落盘（锁外调用；失败静默——指标非关键数据）。"""
    path = _state_path()
    if not path:
        return
    try:
        with _lock:
            payload = {
                "max_prompt_tokens": _llm_max_prompt_tokens,
                "max_completion_tokens": _llm_max_completion_tokens,
                "max_records": list(_llm_max_records),
                "max_rollbacks": _max_rollbacks,
            }
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception as e:
        logger.warning("metrics 峰值持久化写盘失败（忽略，不影响主流程）: %s", e)


def restore_llm_max_state() -> bool:
    """从 metrics_state.json 恢复峰值四元组；损坏/缺失返回 False（按零起点）。"""
    global _llm_max_prompt_tokens, _llm_max_completion_tokens, _max_rollbacks
    path = _state_path()
    if not path or not os.path.exists(path):
        return False
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        mp = max(int(data.get("max_prompt_tokens") or 0), 0)
        mc = max(int(data.get("max_completion_tokens") or 0), 0)
        raw_records = data.get("max_records")
        clean = []
        if isinstance(raw_records, list):
            for r in raw_records:
                if isinstance(r, dict):
                    clean.append({
                        "ts": float(r.get("ts") or 0),
                        "prompt_tokens": max(int(r.get("prompt_tokens") or 0), 0),
                        "completion_tokens": max(int(r.get("completion_tokens") or 0), 0),
                    })
        mrb = max(int(data.get("max_rollbacks") or 0), 0)
    except Exception as e:
        logger.warning("metrics 峰值恢复失败（按零起点继续）: %s", e)
        return False
    with _lock:
        _llm_max_prompt_tokens = mp
        _llm_max_completion_tokens = mc
        _llm_max_records.clear()
        _llm_max_records.extend(clean[-_LLM_MAX_RECORDS_CAP:])
        _max_rollbacks = mrb
    return True


def enable_metrics_persistence() -> bool:
    """开启峰值持久化并立即从盘恢复（main.py startup 调用；幂等）。

    返回是否成功恢复了盘上状态（首次运行/无文件 → False，正常）。
    """
    global _persist_enabled
    _persist_enabled = True
    return restore_llm_max_state()


def count_budget_warn() -> None:
    global _budget_warns
    with _lock:
        _budget_warns += 1


def count_budget_exceed() -> None:
    global _budget_exceeds
    with _lock:
        _budget_exceeds += 1


def count_disconnect() -> None:
    global _disconnects
    with _lock:
        _disconnects += 1




def _fmt_metric(name: str, help_text: str, labels: dict | None, value) -> str:
    out = [f"# HELP {name} {help_text}", f"# TYPE {name} counter"]
    if labels:
        lbl = ",".join(f'{k}="{v}"' for k, v in labels.items())
        out.append(f"{name}{{{lbl}}} {value}")
    else:
        out.append(f"{name} {value}")
    return "\n".join(out)


def render_metrics() -> str:
    """渲染全部指标为 Prometheus 文本格式（/api/metrics 返回）。"""
    with _lock:
        events = dict(_event_counts)
        modes = dict(_mode_counts)
        guards = dict(_guard_counts)
        llm_calls, llm_errors = _llm_calls, _llm_errors
        llm_ms, pt, ct = _llm_total_ms, _llm_prompt_tokens, _llm_completion_tokens
        max_pt, max_ct, mrb = _llm_max_prompt_tokens, _llm_max_completion_tokens, _max_rollbacks
        cost = _cost_total_yuan
        bw, be, disc = _budget_warns, _budget_exceeds, _disconnects
        rate_spikes = _rate_spikes
        uptime = time.time() - _started_at

    lines = [
        _fmt_metric("dc_uptime_seconds", "进程运行时长", None, f"{uptime:.0f}"),
        _fmt_metric("dc_events_total", "事件计数（按 type）", None, ""),
    ]
    
    for t, n in sorted(events.items()):
        lines.append(f'dc_event_total{{type="{t}"}} {n}')
    lines.append(_fmt_metric("dc_mode_total", "模式分布（mode_decided）", None, ""))
    for m, n in sorted(modes.items()):
        lines.append(f'dc_mode_total{{mode="{m}"}} {n}')
    lines.append(_fmt_metric("dc_guard_reject_total", "护栏命中（按原因）", None, ""))
    for g, n in sorted(guards.items()):
        lines.append(f'dc_guard_reject_total{{reason="{g}"}} {n}')
    lines.extend([
        _fmt_metric("dc_llm_calls_total", "LLM 调用次数", None, llm_calls),
        _fmt_metric("dc_llm_errors_total", "LLM 调用错误次数", None, llm_errors),
        _fmt_metric("dc_llm_elapsed_ms_total", "LLM 调用耗时累计（ms）", None, f"{llm_ms:.0f}"),
        _fmt_metric("dc_llm_prompt_tokens_total", "LLM 输入 token 累计", None, pt),
        _fmt_metric("dc_llm_completion_tokens_total", "LLM 输出 token 累计", None, ct),
        _fmt_metric("dc_llm_max_prompt_tokens", "单次调用输入 token 最大值", None, max_pt),
        _fmt_metric("dc_llm_max_completion_tokens", "单次调用输出 token 最大值", None, max_ct),
        _fmt_metric("dc_llm_max_rollbacks_total", "单次峰值回滚次数", None, mrb),
        _fmt_metric("dc_cost_yuan_total", "成本估算累计（元）", None, f"{cost:.4f}"),
        _fmt_metric("dc_budget_warns_total", "预算 75% 预警次数", None, bw),
        _fmt_metric("dc_budget_exceeds_total", "预算超限次数", None, be),
        _fmt_metric("dc_disconnects_total", "断线次数（WS close）", None, disc),
        _fmt_metric("dc_rate_spikes_total", "token 速率突增告警次数（C7）", None, rate_spikes),
    ])
    
    hist_text = render_histograms()
    if hist_text:
        lines.append(hist_text)
    return "\n".join(lines)


def snapshot() -> dict:
    """JSON 快照（/api/metrics?format=json 或前端仪表直接消费）。"""
    with _lock:
        hist_keys = sorted(_histograms)
        data = {
            "uptime_s": round(time.time() - _started_at, 1),
            "events": dict(_event_counts),
            "modes": dict(_mode_counts),
            "guards": dict(_guard_counts),
            "llm_calls": _llm_calls,
            "llm_errors": _llm_errors,
            "llm_elapsed_ms": round(_llm_total_ms, 1),
            "prompt_tokens": _llm_prompt_tokens,
            "completion_tokens": _llm_completion_tokens,
            "max_prompt_tokens": _llm_max_prompt_tokens,
            "max_completion_tokens": _llm_max_completion_tokens,
            "max_rollbacks": _max_rollbacks,
            "max_records": list(_llm_max_records),
            "cost_yuan": round(_cost_total_yuan, 4),
            "budget_warns": _budget_warns,
            "budget_exceeds": _budget_exceeds,
            "disconnects": _disconnects,
            "rate_spikes": _rate_spikes,
        }
    
    data["histograms"] = {name: histogram_quantiles(name) for name in hist_keys}
    return data


def reset_for_test() -> None:
    """测试隔离：清空全部计数。"""
    global _llm_calls, _llm_errors, _llm_total_ms, _llm_prompt_tokens, _llm_completion_tokens
    global _cost_total_yuan, _budget_warns, _budget_exceeds, _disconnects
    global _rate_spikes
    global _llm_max_prompt_tokens, _llm_max_completion_tokens, _max_rollbacks
    global _persist_enabled
    with _lock:
        _event_counts.clear()
        _mode_counts.clear()
        _guard_counts.clear()
        _llm_calls = _llm_errors = 0
        _llm_total_ms = 0.0
        _llm_prompt_tokens = _llm_completion_tokens = 0
        _llm_max_prompt_tokens = _llm_max_completion_tokens = 0
        _llm_max_records.clear()
        _max_rollbacks = 0
        _cost_total_yuan = 0.0
        _budget_warns = _budget_exceeds = _disconnects = 0
        _histograms.clear()
        _token_rate_samples.clear()
        _rate_spikes = 0
        _persist_enabled = False  # 测试默认回到「不碰盘」状态；持久化用例自行 enable
