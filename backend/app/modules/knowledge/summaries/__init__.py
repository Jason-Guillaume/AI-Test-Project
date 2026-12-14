"""知识中心证据摘要运行时子包入口。"""
from __future__ import annotations

from app.modules.knowledge.summaries.engine import (
    SummaryRunResult,
    mark_aggregate_summaries_stale,
    mark_document_summaries_stale,
    summarize_aggregate,
    summarize_document,
    summarize_section,
)
from app.modules.knowledge.summaries.jobs import (
    cancel_summary_job,
    enqueue_summary_job,
    get_summary_job,
    handle_knowledge_summary_job,
    preview_summary_job,
    register_summary_job_handler,
    retry_summary_job,
)
from app.modules.knowledge.summaries.model_binding import (
    SummaryModelBinding,
    call_summary_llm,
    resolve_effective_summary_model,
)
from app.modules.knowledge.summaries.review import list_summaries, review_summary
from app.modules.knowledge.summaries.router import router

# 模块加载时幂等注册后台任务执行器
register_summary_job_handler()

__all__ = [
    "SummaryModelBinding",
    "SummaryRunResult",
    "call_summary_llm",
    "cancel_summary_job",
    "enqueue_summary_job",
    "get_summary_job",
    "handle_knowledge_summary_job",
    "list_summaries",
    "mark_aggregate_summaries_stale",
    "mark_document_summaries_stale",
    "preview_summary_job",
    "register_summary_job_handler",
    "resolve_effective_summary_model",
    "retry_summary_job",
    "review_summary",
    "router",
    "summarize_aggregate",
    "summarize_document",
    "summarize_section",
]
