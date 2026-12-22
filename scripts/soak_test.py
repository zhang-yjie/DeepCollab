# -*- coding: utf-8 -*-
"""soak_test.py — 第二批测试计划 #10：soak 7x24 回归脚本（缺口 C6/P2，G4/G1/E14）。

编排真实后端（uvicorn + 隔离 data 目录，真实 LLM key 从现有 config 复制）：
- 混合难度任务集（solo 简单 / 中等 / plan 复杂）连续跑
- 定时 kill-9 演练（强杀后端进程 → 重启 → 检查点恢复验证：RTO/RPO）
- 定时资源采样（RSS / 句柄 / 连接数，标准库双平台实现，psutil 可选增强）
- 时长分档统计 + 成功率 / RSS 增量 / RTO / RPO 报告

通过标准（首轮标定）：单会话 24h 成功率 >= 90%、多会话 >= 70%；RSS 增量 < 20%；
RTO <= 30s、RPO = 0（检查点不丢已落库消息）。

用法（Windows PowerShell / Linux 均可用）：
    python scripts/soak_test.py --duration 120 --kill-every 60 --sample-every 30   # 短时冒烟
    python scripts/soak_test.py --duration 86400 --kill-every 21600 --sample-every 600  # 7x24 实跑
"""
import argparse
import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = int(os.environ.get("DEEPCOLLAB_BACKEND_PORT", "8700"))
WS_URL = f"ws://127.0.0.1:{PORT}/ws/chat"


TASKS = [
    
    {"name": "solo-simple", "content": "在 workspace 里创建一个 hello.txt，内容为 hello world（用 file_write 工具，不要问）"},
    
    {"name": "mid-explore", "content": "浏览 workspace 根目录（file_list），列出所有文件并说明其中 2 个文件的用途"},
    
    {"name": "plan-complex", "content": "规划并实现一个计算器 CLI（加法/减法），先出计划再确认，确认后再实现"},
]

DURATION_BUCKETS = [(30, "<=30s"), (120, "30-120s"), (float("inf"), ">120s")]




def _sample_windows(pid: int) -> dict:
    import ctypes

    PROCESS_QUERY_INFORMATION = 0x0400
    PROCESS_VM_READ = 0x0010

    class _PMC(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

    try:
        h = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
        pmc = _PMC()
        ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), ctypes.sizeof(pmc))
        handles = ctypes.c_ulong()
        ctypes.windll.kernel32.GetProcessHandleCount(h, ctypes.byref(handles))
        ctypes.windll.kernel32.CloseHandle(h)
        return {"rss_bytes": pmc.WorkingSetSize, "handles": handles.value}
    except Exception:
        return {"rss_bytes": 0, "handles": 0}


def _sample_posix(pid: int) -> dict:
    rss = handles = 0
    try:
        with open(f"/proc/{pid}/statm") as f:
            rss = int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    except Exception:
        pass
    try:
        handles = len(os.listdir(f"/proc/{pid}/fd"))
    except Exception:
        pass
    return {"rss_bytes": rss, "handles": handles}


def sample_resources(pid: int) -> dict:
    if os.name == "nt":
        return _sample_windows(pid)
    return _sample_posix(pid)




def start_backend(data_dir: str) -> subprocess.Popen:
    env = dict(os.environ)
    env["SUPERGUY_DATA_DIR"] = data_dir
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app", "--port", str(PORT), "--log-level", "warning"],
        cwd=BACKEND_ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return proc


def kill9(proc: subprocess.Popen) -> None:
    """强杀（kill -9 语义）：Windows 用 TerminateProcess，POSIX 用 SIGKILL。

    杀前存活检查：进程已自行退出（soak 探测场景）时 PID 可能被系统回收复用——
    此时 os.kill 会误杀无关进程（review 修复）。
    """
    if proc.poll() is not None:
        return  
    try:
        os.kill(proc.pid, signal.SIGKILL)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass


async def wait_backend_ready(timeout_s: float = 30.0) -> bool:
    import urllib.request

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/metrics", timeout=1):
                return True
        except Exception:
            await asyncio.sleep(0.5)
    return False




async def run_task(conv_id: str, content: str, timeout_s: float = 300.0) -> dict:
    """发一条任务消息，收事件直到 done/error/pipeline_abort。返回 {ok, elapsed_s, events}。"""
    import websockets

    t0 = time.time()
    events = []
    try:
        async with websockets.connect(WS_URL, open_timeout=10) as ws:
            await ws.send(json.dumps({"type": "chat", "conversation_id": conv_id, "content": content}))
            while time.time() - t0 < timeout_s:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=timeout_s - (time.time() - t0))
                except asyncio.TimeoutError:
                    break
                ev = json.loads(raw)
                events.append(ev.get("type"))
                if ev.get("type") in ("done", "error", "pipeline_abort"):
                    break
    except Exception as e:
        return {"ok": False, "elapsed_s": round(time.time() - t0, 1), "events": events, "error": str(e)}
    done = "done" in events
    return {"ok": done, "elapsed_s": round(time.time() - t0, 1), "events": events, "error": None}


async def verify_recovery(conv_id: str, retries: int = 5) -> dict:
    """kill-9 后恢复验证：重连同一会话发继续消息 → 记录 RTO；RPO 由检查点保证（消息不丢）。

    kill 后端口释放/进程就绪有时序差——带重试（每次间隔 2s），RTO 记首次成功时刻。
    """
    for i in range(retries):
        t0 = time.time()
        r = await run_task(conv_id, "继续（soak 恢复验证）", timeout_s=60)
        if r["ok"]:
            return {"rto_s": round(time.time() - t0, 1), "ok": True, "events": r["events"], "attempt": i + 1}
        await asyncio.sleep(2)
    return {"rto_s": round(time.time() - t0, 1), "ok": False, "events": r["events"], "attempt": retries}




async def main_loop(args) -> dict:
    data_dir = args.data_dir or tempfile.mkdtemp(prefix="dc_soak_")
    os.makedirs(data_dir, exist_ok=True)
    
    src_cfg = os.path.join(BACKEND_ROOT, "backend", "data", "config.json")
    dst_cfg = os.path.join(data_dir, "config.json")
    if os.path.exists(src_cfg) and not os.path.exists(dst_cfg):
        shutil.copyfile(src_cfg, dst_cfg)
        if os.path.exists(src_cfg + ".bak"):
            shutil.copyfile(src_cfg + ".bak", dst_cfg + ".bak")

    proc = start_backend(data_dir)
    if not await wait_backend_ready():
        kill9(proc)
        return {"error": "后端启动失败", "data_dir": data_dir}
    print(f"[soak] 后端就绪 pid={proc.pid} data_dir={data_dir}", flush=True)

    stats = {"tasks": 0, "ok": 0, "fail": 0, "elapsed": [], "kills": 0, "rto": [], "samples": []}
    stats["samples"].append({"t": 0, **sample_resources(proc.pid)})
    conv_id = f"soak-{int(time.time())}"
    t_start = time.time()
    task_idx = 0
    stop = asyncio.Event()

    
    async def sampler() -> None:
        last_sample = 0.0
        while not stop.is_set():
            await asyncio.sleep(1)
            if args.sample_every > 0 and (time.time() - t_start) >= last_sample + args.sample_every:
                last_sample = time.time() - t_start
                s = sample_resources(proc.pid)
                stats["samples"].append({"t": round(last_sample), **s})
                print(f"[soak] 采样 #{len(stats['samples'])} RSS={s['rss_bytes'] / 1024 / 1024:.1f}MB "
                      f"handles={s['handles']}", flush=True)

    async def killer() -> None:
        last_kill = time.time()
        while not stop.is_set():
            await asyncio.sleep(1)
            if args.kill_every <= 0 or time.time() - last_kill < args.kill_every:
                continue
            nonlocal proc
            print(f"[soak] kill-9 演练 #{stats['kills'] + 1} …", flush=True)
            kill9(proc)
            await asyncio.sleep(1.5)  
            proc = start_backend(data_dir)
            if not await wait_backend_ready():
                stats["fail"] += 1
                break
            rec = await verify_recovery(conv_id)
            stats["kills"] += 1
            stats["rto"].append(rec["rto_s"])
            print(f"[soak] 恢复完成 RTO={rec['rto_s']}s ok={rec['ok']}", flush=True)
            last_kill = time.time()

    bg = [asyncio.create_task(sampler()), asyncio.create_task(killer())]

    try:
        while time.time() - t_start < args.duration:
            
            task = TASKS[task_idx % len(TASKS)]
            task_idx += 1
            r = await run_task(conv_id, task["content"], timeout_s=args.task_timeout)
            stats["tasks"] += 1
            stats["ok" if r["ok"] else "fail"] += 1
            stats["elapsed"].append(r["elapsed_s"])
            print(f"[soak] task#{stats['tasks']} {task['name']} "
                  f"{'OK' if r['ok'] else 'FAIL(' + str(r.get('error')) + ')'} {r['elapsed_s']}s", flush=True)

            
            await asyncio.sleep(max(1, args.task_gap))
    finally:
        stop.set()
        for t in bg:
            t.cancel()
        kill9(proc)

    
    ok_rate = stats["ok"] / stats["tasks"] if stats["tasks"] else 0.0
    buckets = {label: 0 for _, label in DURATION_BUCKETS}
    for e in stats["elapsed"]:
        for limit, label in DURATION_BUCKETS:
            if e <= limit:
                buckets[label] += 1
                break
    rss_delta = 0.0
    if len(stats["samples"]) >= 2:
        r0 = stats["samples"][0]["rss_bytes"]
        rn = stats["samples"][-1]["rss_bytes"]
        rss_delta = (rn - r0) / r0 * 100 if r0 else 0.0
    report = {
        "duration_s": round(time.time() - t_start, 1),
        "tasks": stats["tasks"], "ok": stats["ok"], "fail": stats["fail"],
        "ok_rate": round(ok_rate, 3),
        "elapsed_buckets": buckets,
        "avg_elapsed_s": round(sum(stats["elapsed"]) / len(stats["elapsed"]), 1) if stats["elapsed"] else None,
        "kills": stats["kills"], "rto_s": stats["rto"],
        "rss_delta_pct": round(rss_delta, 1),
        "samples": stats["samples"],
        "data_dir": data_dir,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    print("[soak] 通过标准（首轮标定）：单会话 24h >= 90%、多会话 >= 70%；"
          "RSS 增量 < 20%；RTO <= 30s、RPO=0（检查点保证）", flush=True)
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="soak 7x24 回归（C6）")
    ap.add_argument("--duration", type=int, default=120, help="总运行秒数（7x24 用 86400）")
    ap.add_argument("--kill-every", type=int, default=0, help="每 N 秒 kill-9 演练（0=禁用）")
    ap.add_argument("--sample-every", type=int, default=30, help="每 N 秒资源采样")
    ap.add_argument("--task-gap", type=int, default=2, help="任务间隔秒数")
    ap.add_argument("--task-timeout", type=int, default=300, help="单任务超时秒数")
    ap.add_argument("--data-dir", default=None, help="隔离数据目录（默认临时目录）")
    args = ap.parse_args(argv)

    report = asyncio.run(main_loop(args))
    if report.get("error"):
        print(f"[soak] 失败: {report['error']}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
