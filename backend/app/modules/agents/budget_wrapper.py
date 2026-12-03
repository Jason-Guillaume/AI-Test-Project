"""V3 基于 Pydantic AI WrapperModel 的逐请求预算预留、max_tokens 钳制与精确核销封装。

每次真正发往供应商的 request / request_stream 调用前都会按当前 messages（含系统提示词、历史消息与工具返回结果）
与 tools schema 重新估算输入并原子预留预算，结束后立即核销并释放未使用额度；异常时按 uncertain 保留不确定预算。
"""
from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings
from sqlalchemy.orm import Session

from app.modules.agents.budget_ledger import (
    compute_estimated_cost_decimal,
    reconcile_task_budget,
    reserve_task_budget,
    resolve_pricing_meta,
    to_decimal,
)
from app.modules.agents.context_manager import estimate_tokens_marked
from app.modules.agents.model_center import ModelCenterService
from app.modules.agents.models import ModelConfig
from app.modules.agents.workspace_models import SuperAgentTask

_ZERO = Decimal("0.000000")


@dataclass
class PerRequestBudgetTracker:
    """聚合单次角色运行中所有实际供应商请求的 Token、估算成本与权威账单金额。"""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    estimated_cost_usd: Decimal = _ZERO
    actual_billed_cost_usd: Decimal | None = None
    usage_source: str = "estimated"
    request_count: int = 0
    pricing_status: str = "free"
    pricing_version: str = ""
    pricing_source: str = "model_config"
    currency: str = "USD"


def estimate_request_input_tokens(
    messages: list[ModelMessage],
    model_request_parameters: ModelRequestParameters,
) -> int:
    """估算单次实际供应商请求的完整输入 Token（系统提示词 + 历史消息 + 工具返回 + 工具 Schema）。"""
    parts_text: list[str] = []
    for msg in messages:
        for part in getattr(msg, "parts", None) or []:
            content = getattr(part, "content", None)
            if content is not None:
                parts_text.append(str(content))
            args = getattr(part, "args", None)
            if args is not None:
                parts_text.append(str(args))
            tname = getattr(part, "tool_name", None)
            if tname:
                parts_text.append(str(tname))
    for tool_def in getattr(model_request_parameters, "function_tools", None) or []:
        parts_text.append(f"{tool_def.name}:{tool_def.description or ''}:{json.dumps(tool_def.parameters_json_schema or {}, ensure_ascii=False)}")
    for out_tool in getattr(model_request_parameters, "output_tools", None) or []:
        parts_text.append(f"{out_tool.name}:{json.dumps(out_tool.parameters_json_schema or {}, ensure_ascii=False)}")
    joined = "\n".join(parts_text)
    return max(64, estimate_tokens_marked(joined) + 64)


def _extract_request_usage(
    usage: Any,
    *,
    cfg: ModelConfig | None,
    fallback_input: int,
    fallback_output_text: str,
) -> tuple[int, int, int, int, str, Decimal | None]:
    in_tok = int(getattr(usage, "input_tokens", 0) or 0)
    out_tok = int(getattr(usage, "output_tokens", 0) or 0)
    cache_read = int(getattr(usage, "cache_read_tokens", 0) or 0)
    details = getattr(usage, "details", None) or {}
    reasoning = int(details.get("reasoning_tokens", 0) or 0) if isinstance(details, dict) else 0
    raw_cost = getattr(usage, "cost", None)
    billed_cost = to_decimal(raw_cost) if raw_cost is not None else None

    if (in_tok > 0 or out_tok > 0) and cfg is not None and cfg.provider != "test_double":
        return in_tok, out_tok, cache_read, reasoning, "provider", billed_cost
    est_out = max(1, estimate_tokens_marked(fallback_output_text))
    return fallback_input, est_out, 0, 0, "estimated", None


def _clamp_settings(model_settings: ModelSettings | None, clamped_max_tokens: int | None) -> ModelSettings | None:
    if not clamped_max_tokens:
        return model_settings
    merged: dict[str, Any] = dict(model_settings or {})
    existing = merged.get("max_tokens")
    merged["max_tokens"] = min(int(existing), int(clamped_max_tokens)) if existing else int(clamped_max_tokens)
    return merged  # type: ignore[return-value]


class BudgetEnforcingModel(WrapperModel):
    """在每一次实际供应商请求边界执行原子预算预占、输出钳制与精准核销的模型包装器。"""

    def __init__(
        self,
        wrapped: Model,
        *,
        db: Session,
        task: SuperAgentTask,
        model_cfg: ModelConfig | None,
        role_name: str,
        worker_run_id: int | None = None,
    ) -> None:
        super().__init__(wrapped)
        self._db = db
        self._task = task
        self._cfg = model_cfg
        self._role_name = role_name
        self._worker_run_id = worker_run_id
        p_status, p_ver, p_src = resolve_pricing_meta(model_cfg)
        self.tracker = PerRequestBudgetTracker(pricing_status=p_status, pricing_version=p_ver, pricing_source=p_src)

    @property
    def stream_function(self) -> Any:
        return getattr(self.wrapped, "stream_function", True)

    @property
    def client(self) -> Any:
        return getattr(self.wrapped, "client", None)

    def _reserve_for_call(
        self, messages: list[ModelMessage], params: ModelRequestParameters
    ) -> tuple[dict[str, Any], int]:
        self.tracker.request_count += 1
        input_est = estimate_request_input_tokens(messages, params)
        hold = reserve_task_budget(
            self._db,
            self._task,
            exact_input_tokens=input_est,
            model_cfg=self._cfg,
            role_name=self._role_name,
            worker_run_id=self._worker_run_id,
            request_limit=1,
            per_request=True,
            request_seq=self.tracker.request_count,
        )
        return hold, input_est

    def _settle_call(
        self,
        hold: dict[str, Any],
        usage: Any,
        *,
        fallback_input: int,
        fallback_output_text: str,
    ) -> None:
        in_tok, out_tok, cached, reasoning, source, billed = _extract_request_usage(
            usage, cfg=self._cfg, fallback_input=fallback_input, fallback_output_text=fallback_output_text
        )
        est_cost = compute_estimated_cost_decimal(
            self._cfg, input_tokens=in_tok, output_tokens=out_tok, cached_tokens=cached, reasoning_tokens=reasoning
        )
        ModelCenterService.record_model_usage(
            self._cfg, input_tokens=in_tok, output_tokens=out_tok, usage_source=source
        )
        reconcile_task_budget(
            self._db,
            self._task,
            hold,
            in_tok + out_tok,
            est_cost,
            charge_actual=(source == "provider"),
            billed_cost_usd=billed,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cached_tokens=cached,
            reasoning_tokens=reasoning,
        )
        self.tracker.input_tokens += in_tok
        self.tracker.output_tokens += out_tok
        self.tracker.cached_tokens += cached
        self.tracker.reasoning_tokens += reasoning
        self.tracker.estimated_cost_usd += est_cost
        if billed is not None:
            self.tracker.actual_billed_cost_usd = (self.tracker.actual_billed_cost_usd or _ZERO) + billed
        if source == "provider":
            self.tracker.usage_source = "provider"

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        hold, input_est = self._reserve_for_call(messages, model_request_parameters)
        settled = False
        try:
            bounded_settings = _clamp_settings(model_settings, hold.get("clamped_max_tokens"))
            response = await self.wrapped.request(messages, bounded_settings, model_request_parameters)
            fallback_out = " ".join(str(getattr(p, "content", "") or getattr(p, "args", "")) for p in (response.parts or []))
            self._settle_call(hold, response.usage, fallback_input=input_est, fallback_output_text=fallback_out)
            settled = True
            return response
        finally:
            if not settled:
                reconcile_task_budget(self._db, self._task, hold, 0, _ZERO, uncertain=True)

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: Any | None = None,
    ) -> AsyncGenerator[StreamedResponse]:
        hold, input_est = self._reserve_for_call(messages, model_request_parameters)
        settled = False
        try:
            bounded_settings = _clamp_settings(model_settings, hold.get("clamped_max_tokens"))
            async with self.wrapped.request_stream(
                messages, bounded_settings, model_request_parameters, run_context
            ) as response_stream:
                yield response_stream
                raw_usage = response_stream.usage
                usage = raw_usage() if callable(raw_usage) else raw_usage
                resp = response_stream.get()
                fallback_out = " ".join(str(getattr(p, "content", "") or getattr(p, "args", "")) for p in (resp.parts or []))
                self._settle_call(hold, usage, fallback_input=input_est, fallback_output_text=fallback_out)
                settled = True
        finally:
            if not settled:
                reconcile_task_budget(self._db, self._task, hold, 0, _ZERO, uncertain=True)
