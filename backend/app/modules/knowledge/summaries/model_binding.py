"""摘要对话模型绑定解析与受控出站调用适配器。

职责边界：
- 严格复用 `app.modules.knowledge.model_lookup`（SQLAlchemy Core），严禁反向导入 agents 模块；
- 仅允许解析与调用 `model_kind == "chat"` 模型，明确拒绝 embedding / rerank 模型；
- 所有远程调用通过 `app.core.outbound_http.build_guarded_client` 执行 SSRF 防护；
- 严禁在日志或异常消息中输出明文 API Key 或原始业务文档内容。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx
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
from app.modules.knowledge.summaries.templates import PROMPT_VERSION

SummaryLLMAdapter = Callable[
    ["SummaryModelBinding", str, str, int, float],
    tuple[str, dict[str, Any]],
]

_EVIDENCE_ID_RE = re.compile(r"\[evidence_id=([A-Za-z0-9_.:-]+)\]")


class SummaryLLMError(AppError):
    """摘要对话模型调用异常（携带脱敏故障分类）。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 502,
        failure_category: str = "upstream_error",
    ) -> None:
        super().__init__(status_code, "SUMMARY_LLM_ERROR", message)
        self.failure_category = failure_category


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


def compute_chat_fingerprint(
    cfg: ModelConfigRecord,
    *,
    prompt_version: str = PROMPT_VERSION,
) -> str:
    """生成摘要对话模型的确定性指纹（chat:<sha256[:24]>）。"""
    parsed = urlparse(cfg.base_url or "")
    endpoint_identity = f"{parsed.netloc.lower()}{parsed.path.rstrip('/')}" if parsed.netloc else cfg.provider
    raw = f"{cfg.provider}|{endpoint_identity}|{cfg.model_id}|{prompt_version}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"chat:{digest}"


def _build_available_binding(cfg: ModelConfigRecord, source: str) -> SummaryModelBinding:
    return SummaryModelBinding(
        available=True,
        source=source,
        config=cfg,
        fingerprint=compute_chat_fingerprint(cfg),
    )


def resolve_effective_summary_model(
    db: Session,
    organization_id: int,
    kb: Any = None,
    override_model_id: int | None = None,
) -> SummaryModelBinding:
    """按优先级解析摘要对话模型：显式覆盖 > 知识库绑定 > 组织默认 chat 模型 > unavailable。

    强制约束：仅允许 `model_kind == "chat"`，传入 embedding/rerank 模型时立即拒绝。
    若未配置任何可用对话模型，则返回 `available=False` 而不在读取路径抛出异常。
    """
    if override_model_id is not None:
        cfg = get_active_model_config(
            db,
            organization_id=organization_id,
            model_config_id=override_model_id,
            expected_kind="chat",
        )
        if cfg is None:
            raise AppError(404, "SUMMARY_MODEL_NOT_FOUND", f"未找到可用的摘要对话模型配置 #{override_model_id}")
        return _build_available_binding(cfg, "override")

    kb_model_id = getattr(kb, "summary_model_id", None) if kb is not None else None
    if kb_model_id is not None:
        cfg = get_active_model_config(
            db,
            organization_id=organization_id,
            model_config_id=int(kb_model_id),
            expected_kind="chat",
        )
        if cfg is not None:
            return _build_available_binding(cfg, "kb")

    try:
        default_cfg = get_org_default_model_config(db, organization_id=organization_id, model_kind="chat")
    except AppError as exc:
        return SummaryModelBinding(
            available=False,
            source="unavailable",
            unavailable_reason=exc.message,
        )

    if default_cfg is not None:
        return _build_available_binding(default_cfg, "org_default")

    return SummaryModelBinding(
        available=False,
        source="unavailable",
        unavailable_reason="未配置可用的对话模型（chat），请先在模型中心启用对话模型或使用原文抽取兜底",
    )


def _run_test_double_response(user_prompt: str, cfg: ModelConfigRecord) -> tuple[str, dict[str, Any]]:
    """隔离测试环境下的确定性 test_double 摘要响应（严禁在非测试环境启用）。"""
    evidence_ids = list(dict.fromkeys(_EVIDENCE_ID_RE.findall(user_prompt)))
    primary_ids = evidence_ids[:2] if evidence_ids else []
    payload = {
        "schema_version": 1,
        "abstract": "基于已验证原文证据生成的结构化知识摘要（测试替身模型输出）。",
        "source_facts": (
            [{"text": "原文已明确记录核心业务行为与输入输出要求。", "evidence_ids": primary_ids[:1]}]
            if primary_ids
            else []
        ),
        "source_rules": (
            [{"text": "系统需遵循原文约定的校验与约束规则。", "evidence_ids": primary_ids[-1:]}]
            if primary_ids
            else []
        ),
        "source_constraints": [],
        "terms": [],
        "stated_flows": [],
        "test_suggestions": (
            [
                {
                    "kind": "inference",
                    "title": "验证关键规则的正常与异常边界",
                    "rationale": "基于已引用原文条款设计等价类与异常流用例。",
                    "evidence_ids": primary_ids[:1],
                }
            ]
            if primary_ids
            else []
        ),
        "unknowns": [],
        "limitations": [],
    }
    usage = {
        "prompt_tokens": max(1, len(user_prompt) // 4),
        "completion_tokens": 120,
        "total_tokens": max(1, len(user_prompt) // 4) + 120,
        "model_id": cfg.model_id,
        "provider": "test_double",
        "latency_ms": 1.0,
    }
    return json.dumps(payload, ensure_ascii=False), usage


def _build_chat_endpoint(base_url: str) -> str:
    clean = base_url.strip().rstrip("/")
    if not clean:
        raise SummaryLLMError("摘要对话模型未配置有效的接口地址", status_code=422, failure_category="config_error")
    if clean.endswith("/chat/completions"):
        return clean
    return f"{clean}/chat/completions"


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


def _parse_chat_completion_body(data: Any, cfg: ModelConfigRecord, latency_ms: float) -> tuple[str, dict[str, Any]]:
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
    usage = {
        "prompt_tokens": int(raw_usage.get("prompt_tokens") or 0),
        "completion_tokens": int(raw_usage.get("completion_tokens") or 0),
        "total_tokens": int(raw_usage.get("total_tokens") or 0),
        "model_id": cfg.model_id,
        "provider": cfg.provider,
        "latency_ms": round(latency_ms, 2),
    }
    return content, usage


def call_summary_llm(
    binding: SummaryModelBinding,
    *,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 1600,
    timeout_seconds: float | None = None,
    adapter: SummaryLLMAdapter | None = None,
) -> tuple[str, dict[str, Any]]:
    """通过受控出站传输层调用摘要对话模型，返回 `(raw_text, usage_dict)`。"""
    if not binding.available or binding.config is None:
        raise SummaryLLMError(
            binding.unavailable_reason or "摘要对话模型不可用",
            status_code=503,
            failure_category="model_unavailable",
        )
    cfg = binding.config
    if cfg.model_kind != "chat":
        raise SummaryLLMError("仅允许使用 chat 类型模型执行摘要生成", status_code=400, failure_category="config_error")

    eff_timeout = float(timeout_seconds if timeout_seconds is not None else max(5, cfg.timeout_seconds))
    eff_max_tokens = min(max(128, int(max_tokens)), max(256, int(cfg.max_tokens)))

    if adapter is not None:
        return adapter(binding, system_prompt, user_prompt, eff_max_tokens, eff_timeout)

    if cfg.provider == "test_double":
        if not is_test_environment():
            raise SummaryLLMError("test_double 仅允许在隔离测试环境中运行", status_code=422, failure_category="config_error")
        return _run_test_double_response(user_prompt, cfg)

    endpoint = _build_chat_endpoint(cfg.base_url)
    headers = _build_auth_headers(cfg)
    body = {
        "model": cfg.model_id,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.1,
        "max_tokens": eff_max_tokens,
        "response_format": {"type": "json_object"},
    }
    started = time.perf_counter()
    try:
        with build_guarded_client(timeout=eff_timeout) as client:
            resp = client.post(endpoint, headers=headers, json=body)
    except BlockedDestinationError as exc:
        raise SummaryLLMError("摘要模型地址命中 SSRF 出站防护规则，已拦截", status_code=403, failure_category="ssrf_blocked") from exc
    except httpx.TimeoutException as exc:
        raise SummaryLLMError("摘要对话模型请求超时", status_code=504, failure_category="timeout") from exc
    except httpx.HTTPError as exc:
        raise SummaryLLMError("摘要对话模型网络连接失败", status_code=502, failure_category="network_error") from exc

    latency_ms = (time.perf_counter() - started) * 1000.0
    if resp.status_code >= 400:
        raise SummaryLLMError(
            f"摘要对话模型返回错误状态码 HTTP {resp.status_code}",
            status_code=502,
            failure_category="upstream_http_error",
        )
    try:
        parsed = resp.json()
    except ValueError as exc:
        raise SummaryLLMError("摘要对话模型返回无法解析的 JSON 响应", failure_category="protocol_error") from exc
    return _parse_chat_completion_body(parsed, cfg, latency_ms)
