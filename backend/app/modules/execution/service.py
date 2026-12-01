"""全平台唯一统一执行服务门面（向后兼容 re-export）。

按职责已拆分为：
- job_service.py: Job / JobEvent / SSE / ProjectExecutionQuota
- run_service.py: TestRun / TestResult / Artifact
"""
from __future__ import annotations

from app.modules.execution.job_service import JobService
from app.modules.execution.run_service import RunArtifactService


class ExecutionService(JobService, RunArtifactService):
    """统一任务生命周期、调度编排、测试运行汇总、配额与产物托管公共门面。"""


__all__ = ["ExecutionService", "JobService", "RunArtifactService"]
