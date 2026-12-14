#!/usr/bin/env python3
"""AI-Test-Project V2 运行时可靠性受控性能基准脚本。

在隔离测试环境（TEST_DATABASE_URL + REDIS_URL）下采集三项核心实测指标，
并输出结构化 JSON 与中文 Markdown 摘要：
1. 2 个物理 RQ Agent 消费者并发执行 + 1 个阻塞流水线的排队延迟、起止时间与物理重叠时长；
2. 1,200 条持久化会话事件分页读取耗时（逐页与 p50/p95）及进程 RSS 峰值；
3. 20 MiB 合成流水线日志（含中文多字节与合成密钥）的流式脱敏吞吐、分页读取耗时与 RSS 峰值。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import resource
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
BACKEND_DIR = REPO_ROOT / "backend"
for _path in (str(BACKEND_DIR), str(SCRIPT_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def _rss_peak_mib() -> float:
    """获取当前进程历史 RSS 峰值（MiB，兼容 macOS 字节与 Linux KiB）。"""
    raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    divisor = (1024 * 1024) if sys.platform == "darwin" else 1024
    return round(raw / divisor, 2)


def _percentile(samples: list[float], pct: float) -> float:
    """计算样本列表的指定百分位（线性插值，空列表返回 0.0）。"""
    if not samples:
        return 0.0
    ordered = sorted(samples)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    pos = (len(ordered) - 1) * (pct / 100.0)
    low, high = int(pos), min(int(pos) + 1, len(ordered) - 1)
    weight = pos - low
    return round(ordered[low] * (1.0 - weight) + ordered[high] * weight, 3)


def _validate_test_db_url(raw: str) -> str:
    """仅允许显式端口、本机回环地址且库名以 _test 结尾的隔离测试库。"""
    url = urlsplit(raw)
    if url.scheme not in {"postgresql", "postgresql+psycopg"} or url.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError(f"拒绝连接非本机回环 PostgreSQL：{raw}")
    if url.query or url.fragment or not re.fullmatch(r"/[A-Za-z0-9_]+_test", url.path):
        raise ValueError(f"拒绝连接非 _test 隔离测试库：{raw}")
    if not url.port or url.netloc.count("@") > 1:
        raise ValueError(f"数据库 URL 缺少显式端口或格式非法：{raw}")
    return raw


def _git_head_sha() -> str:
    proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True, check=False)
    return proc.stdout.strip() if proc.returncode == 0 else "unknown"


def _bench_block_pipeline(key: str) -> tuple[int, float, float]:
    """RQ 作业：在 pipeline 队列内模拟长阻塞流水线直至收到释放信号。"""
    from rq import get_current_job

    redis = get_current_job().connection
    start = time.time()
    redis.set(f"{key}:pipeline_ready", "1", ex=120)
    assert redis.blpop(f"{key}:release", timeout=90) is not None
    return os.getpid(), start, time.time()


def _bench_agent_work(key: str, enqueue_ts: float, work_delay_s: float) -> dict[str, Any]:
    """RQ 作业：在 agent 队列内执行受控耗时并记录真实进程与时间戳。"""
    from rq import get_current_job

    redis = get_current_job().connection
    start = time.time()
    redis.sadd(f"{key}:agent_pids", os.getpid())
    redis.expire(f"{key}:agent_pids", 120)
    time.sleep(work_delay_s)
    end = time.time()
    return {
        "pid": os.getpid(), "enqueue_ts": round(enqueue_ts, 6),
        "start_ts": round(start, 6), "end_ts": round(end, 6),
        "queue_delay_ms": round((start - enqueue_ts) * 1000.0, 2),
        "wall_ms": round((end - start) * 1000.0, 2),
    }


@contextmanager
def _spawn_rq_consumer(queue_name: str, redis_url: str):
    """启动真实独立的 RQ 消费子进程（burst 模式）。"""
    env = {
        **os.environ, "REDIS_URL": redis_url,
        "PYTHONPATH": f"{BACKEND_DIR}{os.pathsep}{SCRIPT_DIR}",
        "OBJC_DISABLE_INITIALIZE_FORK_SAFETY": "YES",
    }
    cmd = [
        sys.executable, "-m", "app.workers.rq_worker", "--queues", queue_name,
        "--burst", "--name", f"bench-{uuid.uuid4().hex[:12]}",
    ]
    with subprocess.Popen(cmd, cwd=BACKEND_DIR, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as proc:
        try:
            yield proc
            if (code := proc.wait(timeout=90)) != 0:
                raise RuntimeError(f"RQ 消费者异常退出（queue={queue_name}, code={code}）")
        finally:
            if proc.poll() is None:
                proc.kill()


def benchmark_rq_concurrency(redis_url: str, work_delay_s: float) -> dict[str, Any]:
    """实测 2 个物理 Agent 消费者在阻塞流水线期间的真实并发重叠与排队延迟。"""
    from app.modules.execution.rq_routes import resolve_queue
    from redis import Redis
    from rq import Queue

    tag = uuid.uuid4().hex[:12]
    pipe_qname = f"{resolve_queue('pipeline')}_bench_{tag}"
    agent_qname = f"{resolve_queue('superagent_worker')}_bench_{tag}"
    with Redis.from_url(redis_url) as redis, ExitStack() as stack:
        pipe_q, agent_q = Queue(pipe_qname, connection=redis), Queue(agent_qname, connection=redis)
        blocked_job = pipe_q.enqueue("benchmark_runtime_reliability._bench_block_pipeline", tag)
        stack.enter_context(_spawn_rq_consumer(pipe_qname, redis_url))
        try:
            deadline = time.monotonic() + 45.0
            while not redis.exists(f"{tag}:pipeline_ready"):
                if time.monotonic() >= deadline or blocked_job.is_failed:
                    raise RuntimeError("阻塞流水线消费者未在超时内就绪")
                time.sleep(0.05)
            job1 = agent_q.enqueue("benchmark_runtime_reliability._bench_agent_work", tag, time.time(), work_delay_s)
            job2 = agent_q.enqueue("benchmark_runtime_reliability._bench_agent_work", tag, time.time(), work_delay_s)
            with _spawn_rq_consumer(agent_qname, redis_url), _spawn_rq_consumer(agent_qname, redis_url):
                pass
            job1.refresh()
            job2.refresh()
            if not (job1.is_finished and job2.is_finished):
                raise RuntimeError("Agent 基准作业未全部完成")
            res1, res2 = job1.return_value(), job2.return_value()
        finally:
            redis.rpush(f"{tag}:release", "done")
            redis.expire(f"{tag}:release", 60)
        stack.close()
        blocked_job.refresh()
        pipe_pid, pipe_start, pipe_end = blocked_job.return_value()
        redis.delete(f"{tag}:pipeline_ready", f"{tag}:release", f"{tag}:agent_pids")

    overlap_s = round(min(res1["end_ts"], res2["end_ts"]) - max(res1["start_ts"], res2["start_ts"]), 4)
    inside_pipe = all(pipe_start <= r["start_ts"] < r["end_ts"] <= pipe_end for r in (res1, res2))
    return {
        "pipeline_queue": pipe_qname, "agent_queue": agent_qname, "work_delay_s": work_delay_s,
        "pipeline": {
            "pid": pipe_pid, "start_ts": round(pipe_start, 6), "end_ts": round(pipe_end, 6),
            "wall_ms": round((pipe_end - pipe_start) * 1000.0, 2),
        },
        "agents": [res1, res2], "distinct_pids": res1["pid"] != res2["pid"],
        "physical_overlap_s": overlap_s,
        "overlap_verified": overlap_s > 0 and res1["pid"] != res2["pid"] and inside_pipe,
        "rss_peak_mib": _rss_peak_mib(),
    }


def _seed_benchmark_events(session_factory, total_events: int, turn_id: int) -> tuple[int, int, int, int, float]:
    """在隔离测试库写入临时会话与持久化事件，返回 (org_id, user_id, pid, sid, insert_ms)。"""
    from app.modules.agents.models import AgentSession
    from app.modules.agents.workspace_models import SuperAgentEvent
    from app.modules.projects.models import Project
    from app.modules.system.models import Organization, User

    tag = uuid.uuid4().hex[:10]
    with session_factory() as db:
        user = User(username=f"bench_{tag}", email=f"bench_{tag}@example.test", password_hash="bench-unused")
        org = Organization(name=f"基准组织-{tag}", slug=f"bench-org-{tag}")
        db.add_all([user, org])
        db.flush()
        proj = Project(organization_id=org.id, name=f"基准项目-{tag}", key=f"BN{tag[:6].upper()}")
        db.add(proj)
        db.flush()
        chat = AgentSession(project_id=proj.id, user_id=user.id, title="基准分页会话")
        db.add(chat)
        db.flush()
        t0 = time.perf_counter()
        db.add_all([
            SuperAgentEvent(
                project_id=proj.id, session_id=chat.id, event_family="tool.completed",
                payload_json={"turn_id": turn_id, "seq": i, "detail": f"事件载荷-{i}"},
            )
            for i in range(total_events)
        ])
        db.commit()
        return org.id, user.id, proj.id, chat.id, round((time.perf_counter() - t0) * 1000.0, 2)


def benchmark_event_pagination(db_url: str, total_events: int, page_size: int) -> dict[str, Any]:
    """实测持久化会话事件（默认 1,200 条）分页读取耗时与 RSS 峰值。"""
    os.environ["DATABASE_URL"] = _validate_test_db_url(db_url)
    os.environ.setdefault("ENVIRONMENT", "test")
    os.environ.setdefault("SECRET_KEY", "test-v2-secret-key-at-least-32-characters-long")

    from app.modules.agents.conversation_event_history import (
        query_turn_persisted_events,
    )
    from app.modules.system.models import Organization, User
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    engine = create_engine(os.environ["DATABASE_URL"])
    session_factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    turn_id, org_id, user_id = 900001, 0, 0
    try:
        org_id, user_id, pid, sid, insert_ms = _seed_benchmark_events(session_factory, total_events, turn_id)
        page_latencies_ms: list[float] = []
        seen_ids: list[int] = []
        cursor = 0
        t_all = time.perf_counter()
        with session_factory() as db:
            while True:
                t_page = time.perf_counter()
                rows = query_turn_persisted_events(
                    db, project_id=pid, session_id=sid, turn_id=turn_id, after_id=cursor, limit=page_size + 1
                )
                page_latencies_ms.append(round((time.perf_counter() - t_page) * 1000.0, 3))
                batch = rows[:page_size]
                seen_ids.extend(row.id for row in batch)
                if len(rows) <= page_size:
                    break
                cursor = batch[-1].id
        total_read_ms = round((time.perf_counter() - t_all) * 1000.0, 2)
    finally:
        if org_id or user_id:
            with session_factory() as db:
                if org_id and (org_row := db.get(Organization, org_id)):
                    db.delete(org_row)
                if user_id and (user_row := db.get(User, user_id)):
                    db.delete(user_row)
                db.commit()
        engine.dispose()

    return {
        "total_events": total_events, "page_size": page_size, "pages": len(page_latencies_ms),
        "insert_ms": insert_ms, "total_read_ms": total_read_ms,
        "page_latency_ms": {
            "p50": _percentile(page_latencies_ms, 50), "p95": _percentile(page_latencies_ms, 95),
            "max": max(page_latencies_ms) if page_latencies_ms else 0.0, "samples": page_latencies_ms,
        },
        "exact_order_and_count": seen_ids == sorted(set(seen_ids)) and len(seen_ids) == total_events,
        "rss_peak_mib": _rss_peak_mib(),
    }


def benchmark_large_log(log_mib: int, page_bytes: int) -> dict[str, Any]:
    """实测大日志（默认 20 MiB，含中文多字节与合成密钥）流式脱敏与分页读取性能。"""
    from app.modules.automation.reporters import read_log_page
    from app.modules.automation.runner_utils import RunnerLogStream

    secret = "SYNTHETIC_SECRET_ALPHA_0123456789"
    unit = f"[步骤日志] 中文多字节校验😀 token={secret} payload={'X' * 120}\n"
    repeat = max(1, (log_mib * 1024 * 1024) // len(unit.encode("utf-8")))
    raw_text = unit * repeat
    raw_input_bytes = len(raw_text.encode("utf-8"))

    prev_storage = os.environ.get("ARTIFACT_STORAGE_DIR")
    with tempfile.TemporaryDirectory(prefix="atp_bench_log_") as tmpdir:
        os.environ["ARTIFACT_STORAGE_DIR"] = tmpdir
        rel_path = "project_0/log/bench/attempt_1.log"
        abs_path = Path(tmpdir) / rel_path
        abs_path.parent.mkdir(parents=True, exist_ok=True)
        digest, outputs, chunk_chars = hashlib.sha256(), {}, 4096

        t_stream = time.perf_counter()
        with abs_path.open("wb") as fp:
            stream = RunnerLogStream(fp, digest, [secret], outputs)
            for idx in range(0, len(raw_text), chunk_chars):
                stream.feed(raw_text[idx : idx + chunk_chars], progress=True, final=idx + chunk_chars >= len(raw_text))
        stream_s, out_bytes = time.perf_counter() - t_stream, abs_path.stat().st_size

        page_latencies_ms: list[float] = []
        offset = decoded_bytes = 0
        secret_leaked = False
        t_read = time.perf_counter()
        while True:
            t_page = time.perf_counter()
            page = read_log_page(rel_path, offset=offset, limit_bytes=page_bytes)
            page_latencies_ms.append(round((time.perf_counter() - t_page) * 1000.0, 3))
            secret_leaked = secret_leaked or (secret in page["content"])
            decoded_bytes += len(page["content"].encode("utf-8"))
            offset = page["next_offset"]
            if not page["has_more"]:
                break
        read_s = time.perf_counter() - t_read
        os.environ.pop("ARTIFACT_STORAGE_DIR", None) if prev_storage is None else os.environ.__setitem__("ARTIFACT_STORAGE_DIR", prev_storage)

    return {
        "target_mib": log_mib, "input_bytes": raw_input_bytes, "output_bytes": out_bytes,
        "sha256": digest.hexdigest(), "secret_leaked": secret_leaked,
        "stream_redact_s": round(stream_s, 3),
        "stream_throughput_mib_s": round((raw_input_bytes / (1024 * 1024)) / max(stream_s, 1e-6), 2),
        "page_bytes": page_bytes, "pages": len(page_latencies_ms), "paged_read_s": round(read_s, 3),
        "page_latency_ms": {
            "p50": _percentile(page_latencies_ms, 50), "p95": _percentile(page_latencies_ms, 95),
            "max": max(page_latencies_ms) if page_latencies_ms else 0.0,
        },
        "byte_exact_match": offset == out_bytes and decoded_bytes == out_bytes,
        "rss_peak_mib": _rss_peak_mib(),
    }


def render_markdown(report: dict[str, Any]) -> str:
    """将结构化基准结果渲染为中文 Markdown 摘要。"""
    rq, ev, lg = report["rq_concurrency"], report["event_pagination"], report["large_log"]
    delays = [a["queue_delay_ms"] for a in rq["agents"]]
    return "\n".join([
        "# 运行时可靠性受控性能基准报告", "",
        f"- 采集时间（UTC）：`{report['measured_at']}`",
        f"- Git SHA：`{report['git_sha']}`",
        f"- 运行环境：`{report['platform']}` / Python `{report['python_version']}`", "",
        "## 1. 物理 RQ 双 Agent 并发与阻塞流水线隔离",
        f"- 物理重叠时长：`{rq['physical_overlap_s']} s`（双进程隔离：`{rq['distinct_pids']}`，验证通过：`{rq['overlap_verified']}`）",
        f"- Agent 排队延迟（ms）：`{delays}`",
        f"- 阻塞流水线耗时：`{rq['pipeline']['wall_ms']} ms`（PID `{rq['pipeline']['pid']}`）", "",
        "## 2. 持久化会话事件分页读取",
        f"- 样本规模：`{ev['total_events']}` 条（每页 `{ev['page_size']}` 条，共 `{ev['pages']}` 页，严格有序唯一：`{ev['exact_order_and_count']}`）",
        f"- 写入耗时：`{ev['insert_ms']} ms`；全量分页读取耗时：`{ev['total_read_ms']} ms`",
        f"- 单页读取延迟：p50=`{ev['page_latency_ms']['p50']} ms`，p95=`{ev['page_latency_ms']['p95']} ms`，max=`{ev['page_latency_ms']['max']} ms`",
        f"- 进程 RSS 峰值：`{ev['rss_peak_mib']} MiB`", "",
        "## 3. 大规模合成流水线日志流式脱敏与分页读取",
        f"- 输入/输出字节：`{lg['input_bytes']}` / `{lg['output_bytes']}`（约 `{lg['target_mib']} MiB`，密钥零泄漏：`{not lg['secret_leaked']}`）",
        f"- 流式脱敏耗时：`{lg['stream_redact_s']} s`，吞吐：`{lg['stream_throughput_mib_s']} MiB/s`",
        f"- 分页读取（`{lg['page_bytes']}` B/页，共 `{lg['pages']}` 页）：总耗时 `{lg['paged_read_s']} s`，p50=`{lg['page_latency_ms']['p50']} ms`，p95=`{lg['page_latency_ms']['p95']} ms`，字节一致：`{lg['byte_exact_match']}`",
        f"- 进程 RSS 峰值：`{lg['rss_peak_mib']} MiB`",
    ]) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="AI-Test-Project V2 运行时可靠性受控性能基准")
    parser.add_argument("--work-delay-s", type=float, default=0.6, help="单 Agent 基准任务耗时（秒）")
    parser.add_argument("--events", type=int, default=1200, help="持久化会话事件样本数")
    parser.add_argument("--page-size", type=int, default=200, help="事件分页大小")
    parser.add_argument("--log-mib", type=int, default=20, help="合成日志目标体积（MiB）")
    parser.add_argument("--log-page-bytes", type=int, default=65536, help="日志分页读取字节数")
    parser.add_argument("--output-json", type=Path, default=None, help="JSON 结果输出路径")
    parser.add_argument("--output-md", type=Path, default=None, help="Markdown 摘要输出路径")
    args = parser.parse_args()

    db_url = os.getenv("TEST_DATABASE_URL", "postgresql+psycopg://atp_v2:atp_v2_dev_pass@127.0.0.1:5433/testplatform_v2_test")
    redis_url = os.getenv("REDIS_URL") or os.getenv("TEST_REDIS_URL") or "redis://127.0.0.1:6380/14"
    report = {
        "measured_at": datetime.now(UTC).isoformat(), "git_sha": _git_head_sha(),
        "platform": platform.platform(), "python_version": platform.python_version(),
        "rq_concurrency": benchmark_rq_concurrency(redis_url, args.work_delay_s),
        "event_pagination": benchmark_event_pagination(db_url, args.events, args.page_size),
        "large_log": benchmark_large_log(args.log_mib, args.log_page_bytes),
    }
    markdown = render_markdown(report)
    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.output_md:
        args.output_md.parent.mkdir(parents=True, exist_ok=True)
        args.output_md.write_text(markdown, encoding="utf-8")
    print(markdown)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
