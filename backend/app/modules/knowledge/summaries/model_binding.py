"""摘要对话模型绑定解析与受控出站调用适配器（K07 加固）。

职责边界：
- 严格复用 `app.modules.knowledge.model_lookup`（SQLAlchemy Core），严禁反向导入 agents 模块；
- 仅允许解析与调用 `model_kind == "chat"` 模型，明确拒绝 embedding / rerank 模型；
- 所有远程调用通过 `app.core.outbound_http.build_guarded_client` 执行 SSRF 防护；
- 仅对瞬态故障（429/502/503/504/网络超时）执行有界指数退避重试并尊重数值型 `Retry-After`，
  永久错误（400/401/403/404/422）绝不自动重试；不支持 `response_format` 时仅在同供应商同模型降级；
- 严禁在日志或异常消息中输出明文 API Key 或原始业务文档/供应商响应载荷。
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret
from app.core.errors import AppError
from app.core.outbound_http import BlockedDestinationError, build_guarded_client
from app.modules.knowledge.model_lookup import (
    ModelConfigRecord,
    get_active_model_config,
    get_org_default_model_config,
    is_test_environment,
)
from app.modules.knowledge.summaries.budget import SummaryBudgetExceededError, SummaryBudgetLedger, estimate_text_tokens
from app.modules.knowledge.summaries.templates import PROMPT_VERSION

SummaryLLMAdapter = Callable[["SummaryModelBinding", str, str, int, float], tuple[str, dict[str, Any]]]

_EVIDENCE_ID_RE = re.compile(r"\[evidence_id=([A-Za-z0-9_.:-]+)\]")
_TRANSIENT_HTTP_STATUSES = frozenset({429, 502, 503, 504})
_NO_RESPONSE_FORMAT_PROVIDERS = frozenset({"anthropic", "ollama_legacy"})
_JSON_FALLBACK_SUFFIX = "\n请严格仅输出单个合法 JSON 对象，不要包含 Markdown 代码块或任何额外解释文字。"


class SummaryLLMError(AppError):
    """摘要对话模型调用异常（携带脱敏故障分类）。"""
    def __init__(self, message: str, *, status_code: int = 502, code: str = "SUMMARY_LLM_ERROR", failure_category: str = "upstream_error") -> None:
        super().__init__(status_code, code, message)
        self.failure_category = failure_category


class SummaryModelUnavailableError(SummaryLLMError):
    """摘要对话模型不可用且禁止静默回退时抛出的显式异常。"""
    def __init__(self, message: str = "未配置可用的摘要对话模型，且已禁用原文抽取兜底") -> None:
        super().__init__(message, status_code=503, code="SUMMARY_MODEL_UNAVAILABLE", failure_category="model_unavailable")


@dataclass(frozen=True)
class SummaryModelBinding:
    """解析后的摘要对话模型绑定信息与确定性指纹。"""

    available: bool
    source: str  # override / kb / org_default / unavailable
    config: ModelConfigRecord | None = None
    fingerprint: str = ""
    unavailable_reason: str = ""

    @property
    def model_config_id(self) -> int | None:
        return self.config.id if self.config is not None else None

    @property
    def model_name(self) -> str:
        return self.config.name if self.config is not None else ""


def compute_chat_fingerprint(cfg: ModelConfigRecord, *, prompt_version: str = PROMPT_VERSION) -> str:
    """生成摘要对话模型的确定性指纹（chat:<sha256[:24]>）。"""
    parsed = urlparse(cfg.base_url or "")
    endpoint_id = f"{parsed.netloc.lower()}{parsed.path.rstrip('/')}" if parsed.netloc else cfg.provider
    return f"chat:{hashlib.sha256(f'{cfg.provider}|{endpoint_id}|{cfg.model_id}|{prompt_version}'.encode()).hexdigest()[:24]}"


def _build_available_binding(cfg: ModelConfigRecord, source: str) -> SummaryModelBinding:
    return SummaryModelBinding(available=True, source=source, config=cfg, fingerprint=compute_chat_fingerprint(cfg))


def ensure_summary_model_available(binding: SummaryModelBinding, *, allow_extractive_fallback: bool) -> SummaryModelBinding:
    """严格校验 `allow_extractive_fallback=False` 时的模型可用性，禁止静默降级。"""
    if (not binding.available or binding.config is None) and not allow_extractive_fallback:
        raise SummaryModelUnavailableError(binding.unavailable_reason or "未配置可用的摘要对话模型，且已禁用原文抽取兜底")
    return binding


def load_model_pricing(db: Session, model_config_id: int | None) -> dict[str, float] | None:
    """只读查询模型单价；定价未知（unknown 或空值）时返回 None，严禁伪造 0 费用。"""
    if model_config_id is None:
        return None
    row = db.execute(sa.text("SELECT input_price_per_1k, output_price_per_1k, pricing_status FROM model_configs WHERE id = :mid"), {"mid": int(model_config_id)}).mappings().first()
    if row is None or str(row.get("pricing_status") or "").strip().lower() == "unknown":
        return None
    in_p, out_p = row.get("input_price_per_1k"), row.get("output_price_per_1k")
    if in_p is None or out_p is None or float(in_p) < 0.0 or float(out_p) < 0.0:
        return None
    return {"input_cost_per_1k_usd": float(in_p), "output_cost_per_1k_usd": float(out_p)}


def verify_binding_active(db: Session, binding: SummaryModelBinding, *, organization_id: int) -> SummaryModelBinding:
    """发起计费调用前复核模型启用状态与组织归属，防止停用或跨租户模型继续消费。"""
    if not binding.available or binding.config is None:
        raise SummaryModelUnavailableError(binding.unavailable_reason or "摘要对话模型不可用")
    refreshed = get_active_model_config(db, organization_id=organization_id, model_config_id=binding.config.id, expected_kind="chat")
    if refreshed is None:
        raise SummaryModelUnavailableError(f"摘要对话模型 #{binding.config.id} 不存在或不属于当前组织")
    return _build_available_binding(refreshed, binding.source)


def resolve_effective_summary_model(
    db: Session, organization_id: int, kb: Any = None, override_model_id: int | None = None
) -> SummaryModelBinding:
    """按优先级解析摘要对话模型：显式覆盖 > 知识库绑定 > 组织默认 chat 模型 > unavailable。"""
    if override_model_id is not None:
        cfg = get_active_model_config(db, organization_id=organization_id, model_config_id=override_model_id, expected_kind="chat")
        if cfg is None:
            raise AppError(404, "SUMMARY_MODEL_NOT_FOUND", f"未找到可用的摘要对话模型配置 #{override_model_id}")
        return _build_available_binding(cfg, "override")
    kb_model_id = getattr(kb, "summary_model_id", None) if kb is not None else None
    if kb_model_id is not None:
        try:
            cfg = get_active_model_config(db, organization_id=organization_id, model_config_id=int(kb_model_id), expected_kind="chat")
        except AppError as exc:
            return SummaryModelBinding(available=False, source="unavailable", unavailable_reason=exc.message)
        if cfg is not None:
            return _build_available_binding(cfg, "kb")
        return SummaryModelBinding(available=False, source="unavailable", unavailable_reason=f"知识库显式绑定的摘要模型 #{kb_model_id} 不存在、已停用或不属于当前组织")
    try:
        default_cfg = get_org_default_model_config(db, organization_id=organization_id, model_kind="chat")
    except AppError as exc:
        return SummaryModelBinding(available=False, source="unavailable", unavailable_reason=exc.message)
    if default_cfg is not None:
        return _build_available_binding(default_cfg, "org_default")
    return SummaryModelBinding(available=False, source="unavailable", unavailable_reason="未配置可用的对话模型（chat），请先启用对话模型或使用原文抽取兜底")


def _run_test_double_response(user_prompt: str, cfg: ModelConfigRecord) -> tuple[str, dict[str, Any]]:
    """隔离测试环境下的确定性 test_double 摘要响应（严禁在非测试环境启用）。"""
    eids = list(dict.fromkeys(_EVIDENCE_ID_RE.findall(user_prompt)))[:2]
    payload = {
        "schema_version": 1, "abstract": "基于已验证原文证据生成的结构化知识摘要（测试替身模型输出）。",
        "source_facts": [{"text": "原文已明确记录核心业务行为与输入输出要求。", "evidence_ids": eids[:1]}] if eids else [],
        "source_rules": [{"text": "系统需遵循原文约定的校验与约束规则。", "evidence_ids": eids[-1:]}] if eids else [],
        "source_constraints": [], "terms": [], "stated_flows": [], "unknowns": [], "limitations": [],
        "test_suggestions": [{"kind": "inference", "title": "验证关键规则的正常与异常边界", "rationale": "基于已引用原文条款设计等价类与异常流用例。", "evidence_ids": eids[:1]}] if eids else [],
    }
    p_tok = max(1, len(user_prompt) // 4)
    usage = {"prompt_tokens": p_tok, "completion_tokens": 120, "total_tokens": p_tok + 120, "usage_reported": True, "model_id": cfg.model_id, "provider": "test_double", "latency_ms": 1.0}
    return json.dumps(payload, ensure_ascii=False), usage


def _build_chat_endpoint(base_url: str) -> str:
    clean = base_url.strip().rstrip("/")
    if not clean:
        raise SummaryLLMError("摘要对话模型未配置有效的接口地址", status_code=422, failure_category="config_error")
    return clean if clean.endswith("/chat/completions") else f"{clean}/chat/completions"


def _build_auth_headers(cfg: ModelConfigRecord) -> dict[str, str]:
    headers = {"Content-Type": "application/json", **cfg.extra_headers}
    if cfg.encrypted_api_key:
        try:
            api_key = decrypt_secret(cfg.encrypted_api_key)
        except Exception as exc:  # noqa: BLE001
            raise SummaryLLMError("摘要模型凭据解密失败，请检查密钥配置", status_code=500, failure_category="config_error") from exc
        if api_key:
            headers.setdefault("Authorization", f"Bearer {api_key}")
    return headers


def _supports_json_response_format(cfg: ModelConfigRecord) -> bool:
    """根据能力探测结果与供应商已知特性判断是否发送 `response_format` 参数。"""
    probe = cfg.capability_probe_json if isinstance(cfg.capability_probe_json, dict) else {}
    for key in ("supports_response_format", "json_mode", "response_format"):
        if key in probe and probe[key] is not None:
            return bool(probe[key])
    return cfg.provider.strip().lower() not in _NO_RESPONSE_FORMAT_PROVIDERS


def _is_unsupported_response_format_400(resp: httpx.Response) -> bool:
    """识别上游因不支持 `response_format` 返回的 400 错误（仅用于同供应商降级）。"""
    if resp.status_code != 400:
        return False
    lowered = (resp.text or "")[:800].lower()
    return "response_format" in lowered or "json_object" in lowered or "structured output" in lowered


def _compute_backoff_delay(attempt: int, resp: httpx.Response | None, cap_seconds: float) -> float:
    """优先尊重数值型 `Retry-After`（按上限封顶），否则计算指数退避加抖动。"""
    cap = max(0.0, cap_seconds)
    if resp is not None:
        raw = resp.headers.get("Retry-After") or resp.headers.get("retry-after")
        if raw:
            try:
                return max(0.0, min(float(raw.strip()), cap))
            except ValueError:
                pass
    jitter = random.uniform(0.0, 0.25)  # noqa: S311 非安全场景退避抖动
    return min(cap, (0.5 * (2**attempt)) + jitter)


def _classify_http_error(status_code: int) -> tuple[int, str, str]:
    if status_code in (401, 403):
        return status_code, "auth_error", f"摘要对话模型鉴权失败（HTTP {status_code}）"
    if status_code in (400, 404, 422):
        return status_code, "client_error", f"摘要对话模型拒绝请求（HTTP {status_code}）"
    if status_code == 429:
        return 429, "rate_limited", "摘要对话模型触发限流（HTTP 429）"
    return 502, "upstream_http_error", f"摘要对话模型返回错误状态码 HTTP {status_code}"


def _parse_chat_completion_body(
    data: Any, cfg: ModelConfigRecord, latency_ms: float, *, degraded_rf: bool = False
) -> tuple[str, dict[str, Any]]:
    if not isinstance(data, dict):
        raise SummaryLLMError("摘要模型返回非 JSON 对象响应", failure_category="protocol_error")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise SummaryLLMError("摘要模型响应缺少 choices 字段", failure_category="protocol_error")
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise SummaryLLMError("摘要模型返回空文本内容", failure_category="protocol_error")
    raw_usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    p_tok, c_tok, t_tok = int(raw_usage.get("prompt_tokens") or 0), int(raw_usage.get("completion_tokens") or 0), int(raw_usage.get("total_tokens") or 0)
    return content, {
        "prompt_tokens": p_tok, "completion_tokens": c_tok, "total_tokens": t_tok,
        "usage_reported": (p_tok > 0 or c_tok > 0 or t_tok > 0),
        "model_id": cfg.model_id, "provider": cfg.provider,
        "latency_ms": round(latency_ms, 2), "response_format_degraded": degraded_rf,
    }


def _reconcile_safe(ledger: SummaryBudgetLedger | None, res: Any, usage: dict[str, Any] | None, *, uncertain: bool) -> None:
    if ledger is not None and res is not None:
        ledger.reconcile(res, usage, uncertain=uncertain)


def _bound_attempt_timeout(eff_timeout: float, ledger: SummaryBudgetLedger | None, res: Any = None) -> float:
    """用剩余墙钟预算封顶单次请求超时；剩余预算耗尽时释放未发出预留并立即阻断。"""
    if ledger is None:
        return eff_timeout
    rem = ledger.remaining_wall_clock_seconds()
    if rem <= 0.0:
        if res is not None:
            ledger.release_unused(res)
        raise SummaryBudgetExceededError("剩余墙钟预算已耗尽，已阻断出站请求", limit_kind="wall_clock")
    return min(eff_timeout, rem)


def _send_once(
    endpoint: str, headers: dict[str, str], body: dict[str, Any], timeout: float, ledger: SummaryBudgetLedger | None, res: Any
) -> tuple[httpx.Response | None, str | None, Exception | None]:
    try:
        with build_guarded_client(timeout=timeout) as client:
            return client.post(endpoint, headers=headers, json=body), None, None
    except BlockedDestinationError as exc:
        if ledger is not None and res is not None:
            ledger.release_unused(res)
        raise SummaryLLMError("摘要模型地址命中 SSRF 出站防护规则，已拦截", status_code=403, failure_category="ssrf_blocked") from exc
    except httpx.TimeoutException as exc:
        _reconcile_safe(ledger, res, None, uncertain=True)
        return None, "timeout", exc
    except httpx.HTTPError as exc:
        _reconcile_safe(ledger, res, None, uncertain=True)
        return None, "network_error", exc


def _wait_backoff(
    attempt: int, resp: httpx.Response | None, retry_cap: float, ledger: SummaryBudgetLedger | None,
    sleep_fn: Callable[[float], None], cancel_check: Callable[[], bool] | None,
) -> None:
    if cancel_check is not None and cancel_check():
        raise SummaryLLMError("任务已取消，中止重试退避", status_code=499, failure_category="cancelled")
    delay = _compute_backoff_delay(attempt, resp, retry_cap)
    if ledger is not None:
        rem = ledger.remaining_wall_clock_seconds()
        if rem <= 0.0 or delay >= rem:
            raise SummaryBudgetExceededError("剩余墙钟预算不足以继续重试退避", limit_kind="wall_clock")
        delay = min(delay, rem)
    sleep_fn(delay)


def _post_with_retry(
    cfg: ModelConfigRecord, endpoint: str, headers: dict[str, str], system_prompt: str, user_prompt: str,
    eff_max_tokens: int, eff_timeout: float, max_retries: int, retry_cap: float,
    ledger: SummaryBudgetLedger | None, sleep_fn: Callable[[float], None],
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[str, dict[str, Any]]:
    use_rf, degraded_rf, attempt = _supports_json_response_format(cfg), False, 0
    est_in = estimate_text_tokens(system_prompt) + estimate_text_tokens(user_prompt)
    while True:
        if cancel_check is not None and cancel_check():
            raise SummaryLLMError("任务已取消，终止出站模型调用", status_code=499, failure_category="cancelled")
        sys_text = system_prompt if use_rf else f"{system_prompt}{_JSON_FALLBACK_SUFFIX}"
        body: dict[str, Any] = {
            "model": cfg.model_id,
            "messages": [{"role": "system", "content": sys_text}, {"role": "user", "content": user_prompt}],
            "temperature": 0.1, "max_tokens": eff_max_tokens,
        }
        if use_rf:
            body["response_format"] = {"type": "json_object"}
        res = ledger.reserve(est_in, eff_max_tokens) if ledger is not None else None
        attempt_timeout = _bound_attempt_timeout(eff_timeout, ledger, res)
        started = time.perf_counter()
        resp, err_kind, err_exc = _send_once(endpoint, headers, body, attempt_timeout, ledger, res)
        if err_kind is not None:
            if attempt < max_retries:
                _wait_backoff(attempt, None, retry_cap, ledger, sleep_fn, cancel_check)
                attempt += 1
                continue
            status, msg = (504, "摘要对话模型请求超时") if err_kind == "timeout" else (502, "摘要对话模型网络连接失败")
            raise SummaryLLMError(msg, status_code=status, failure_category=err_kind) from err_exc
        assert resp is not None
        latency_ms = (time.perf_counter() - started) * 1000.0
        if use_rf and _is_unsupported_response_format_400(resp):
            _reconcile_safe(ledger, res, None, uncertain=False)
            use_rf, degraded_rf = False, True
            continue
        if resp.status_code in _TRANSIENT_HTTP_STATUSES and attempt < max_retries:
            _reconcile_safe(ledger, res, None, uncertain=(resp.status_code >= 500))
            _wait_backoff(attempt, resp, retry_cap, ledger, sleep_fn, cancel_check)
            attempt += 1
            continue
        if resp.status_code >= 400:
            _reconcile_safe(ledger, res, None, uncertain=(resp.status_code >= 500))
            http_status, cat, msg = _classify_http_error(resp.status_code)
            raise SummaryLLMError(msg, status_code=http_status, failure_category=cat)
        try:
            parsed = resp.json()
        except ValueError as exc:
            _reconcile_safe(ledger, res, None, uncertain=True)
            raise SummaryLLMError("摘要对话模型返回无法解析的 JSON 响应", failure_category="protocol_error") from exc
        content, usage = _parse_chat_completion_body(parsed, cfg, latency_ms, degraded_rf=degraded_rf)
        _reconcile_safe(ledger, res, usage, uncertain=not usage.get("usage_reported", False))
        return content, usage


def call_summary_llm(
    binding: SummaryModelBinding, *, system_prompt: str, user_prompt: str, max_tokens: int = 1600,
    timeout_seconds: float | None = None, adapter: SummaryLLMAdapter | None = None,
    budget_ledger: SummaryBudgetLedger | None = None, max_retries: int | None = None,
    max_retry_after_seconds: float | None = None, sleep_fn: Callable[[float], None] = time.sleep,
    db: Session | None = None, organization_id: int | None = None,
    require_budget_ledger: bool | None = None, cancel_check: Callable[[], bool] | None = None,
) -> tuple[str, dict[str, Any]]:
    """通过受控出站传输层调用摘要对话模型，返回 `(raw_text, usage_dict)`。"""
    if not binding.available or binding.config is None:
        raise SummaryModelUnavailableError(binding.unavailable_reason or "摘要对话模型不可用")
    enforce_ledger = (not is_test_environment()) if require_budget_ledger is None else bool(require_budget_ledger)
    if enforce_ledger and budget_ledger is None:
        raise SummaryBudgetExceededError("生产摘要模型调用必须绑定有效预算账本（fail-closed）", limit_kind="missing_ledger")
    if cancel_check is not None and cancel_check():
        raise SummaryLLMError("任务已取消，终止模型调用", status_code=499, failure_category="cancelled")
    active = verify_binding_active(db, binding, organization_id=organization_id) if (db is not None and organization_id is not None) else binding
    cfg = active.config
    assert cfg is not None
    if cfg.model_kind != "chat":
        raise SummaryLLMError("仅允许使用 chat 类型模型执行摘要生成", status_code=400, failure_category="config_error")
    eff_timeout = float(timeout_seconds if timeout_seconds is not None else max(5, cfg.timeout_seconds))
    eff_max_tokens = min(max(128, int(max_tokens)), max(256, int(cfg.max_tokens)))
    if budget_ledger is not None:
        eff_max_tokens = min(eff_max_tokens, max(128, int(budget_ledger.policy.max_output_tokens)))
    est_in = estimate_text_tokens(system_prompt) + estimate_text_tokens(user_prompt)
    if cfg.context_window > 0 and est_in > cfg.context_window and adapter is None and cfg.provider != "test_double":
        raise SummaryLLMError(f"摘要输入估算 Token（{est_in}）超出模型上下文窗口（{cfg.context_window}），已拒绝发送", status_code=422, failure_category="input_too_large")
    if adapter is not None:
        res = budget_ledger.reserve(est_in, eff_max_tokens) if budget_ledger is not None else None
        attempt_timeout = _bound_attempt_timeout(eff_timeout, budget_ledger, res)
        try:
            text, usage = adapter(active, system_prompt, user_prompt, eff_max_tokens, attempt_timeout)
        except Exception:
            _reconcile_safe(budget_ledger, res, None, uncertain=True)
            raise
        _reconcile_safe(budget_ledger, res, usage, uncertain=False)
        return text, usage
    if cfg.provider == "test_double":
        if not is_test_environment():
            raise SummaryLLMError("test_double 仅允许在隔离测试环境中运行", status_code=422, failure_category="config_error")
        res = budget_ledger.reserve(est_in, eff_max_tokens) if budget_ledger is not None else None
        text, usage = _run_test_double_response(user_prompt, cfg)
        _reconcile_safe(budget_ledger, res, usage, uncertain=False)
        return text, usage
    base_retries = max_retries if max_retries is not None else (budget_ledger.policy.max_retries if budget_ledger else cfg.max_retries)
    retry_cap = max_retry_after_seconds if max_retry_after_seconds is not None else (budget_ledger.policy.max_retry_after_seconds if budget_ledger else 15.0)
    return _post_with_retry(
        cfg, _build_chat_endpoint(cfg.base_url), _build_auth_headers(cfg), system_prompt, user_prompt,
        eff_max_tokens, eff_timeout, max(0, min(3, int(base_retries))), float(retry_cap), budget_ledger, sleep_fn, cancel_check,
    )
