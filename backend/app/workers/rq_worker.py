"""独立 RQ Worker 启动入口模块（供 Docker `rq-worker` 服务直接启动）。

启动方式：
    python -m app.workers.rq_worker
"""
from __future__ import annotations

import argparse
import importlib
import logging
import os
import sys

from app.core.config import settings
from app.core.logging import configure_logging
from app.core.model_registry import register_all_models
from app.modules.execution.engine import execution_engine
from app.modules.execution.rq_routes import consumer_queues

logger = logging.getLogger(__name__)

# 需要自动加载并向 execution_engine 注册 handler 的业务执行器模块清单
HANDLER_MODULES: tuple[str, ...] = (
    "app.modules.automation.executor",
    "app.modules.knowledge.index_rebuild",
    "app.modules.knowledge.summaries.worker",
    "app.modules.test_management.services.case_run_executor",
    "app.modules.web_testing.executor",
)


def register_all_handlers() -> list[str]:
    """先注册全量 ORM 模型并校验外键解析，再导入全部业务执行器模块。"""
    registered_tables = register_all_models(validate_foreign_keys=True)
    logger.info("RQ Worker 已注册 ORM 数据表 %d 张（外键校验通过）", len(registered_tables))
    for mod_path in HANDLER_MODULES:
        try:
            importlib.import_module(mod_path)
        except Exception as exc:  # noqa: BLE001
            logger.error("加载业务任务执行器模块 %s 失败: %s", mod_path, exc)
            raise
    registered = execution_engine.list_registered_handlers()
    logger.info("RQ Worker 已注册任务执行器类型: %s", registered)
    return registered


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AI-Test-Project V2 RQ Execution Worker")
    parser.add_argument(
        "--queues",
        default=os.getenv("RQ_QUEUES", ",".join(consumer_queues())),
        help="逗号分隔的 RQ 队列名称列表，默认轮询全部队列及旧队列",
    )
    parser.add_argument(
        "--burst",
        action="store_true",
        help="队列清空后自动退出（常用于一次性验证或批处理）",
    )
    parser.add_argument(
        "--name",
        default=os.getenv("RQ_WORKER_NAME", ""),
        help="可选自定义 Worker 名称",
    )
    return parser.parse_args(argv)


def run_rq_worker(
    *,
    queues: list[str] | None = None,
    burst: bool = False,
    worker_name: str = "",
) -> None:
    """连接 Redis 并启动 RQ Worker 消费任务队列。"""
    configure_logging()
    register_all_handlers()

    from redis import Redis
    from rq import Queue, Worker

    queue_names = [q.strip() for q in (queues or consumer_queues()) if q.strip()]
    conn = Redis.from_url(settings.REDIS_URL)
    conn.ping()

    rq_queues = [Queue(name, connection=conn) for name in queue_names]
    worker = Worker(
        rq_queues,
        connection=conn,
        name=worker_name or f"atp-rq-{execution_engine.worker_id}",
    )
    logger.info(
        "启动 RQ Worker（name=%s, queues=%s）",
        worker.name,
        queue_names,
    )
    worker.work(burst=burst, with_scheduler=True, dequeue_strategy="round_robin")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    queue_list = [q.strip() for q in args.queues.split(",") if q.strip()]
    run_rq_worker(queues=queue_list, burst=args.burst, worker_name=args.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
