"""独立 RQ 执行进程内的阻塞、计时和中断夹具。"""
import os
import time

from rq import get_current_job

from app.modules.agents.workspace_dispatch import execute_workspace_job


def _block_pipeline(key):
    redis = get_current_job().connection
    start = time.time()
    redis.set(key, "running", ex=90)
    assert redis.blpop(key + ":release", timeout=60)
    return start, time.time()


def _measure_node(jid, claim, key):
    redis = get_current_job().connection
    redis.sadd(key + ":nodes", jid)
    redis.expire(key + ":nodes", 90)
    deadline = time.monotonic() + 40
    while redis.scard(key + ":nodes") != 2:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    start = time.time()
    status = execute_workspace_job(jid, claim)
    return os.getpid(), start, time.time(), status


def _interrupt_after_write(key):
    redis = get_current_job().connection
    redis.incr(key)
    redis.expire(key, 90)
    os._exit(17)
