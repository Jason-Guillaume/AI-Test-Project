"""模型连通性探测、错误分类、能力校验、Pydantic AI 模型构建与 Token 成本记账。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from anthropic import AsyncAnthropic
from openai import AsyncOpenAI
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.openai import OpenAIProvider
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret
from app.core.errors import AppError
from app.core.outbound_http import build_guarded_async_client, build_guarded_client
from app.modules.agents.models import ModelConfig, ModelProvider


@dataclass(frozen=True)
class ModelErrorClassification:
    """标准化模型调用错误分类（用于路由降级与运维诊断）。"""

    category: str  # auth_error / rate_limit / timeout / context_overflow / capability_mismatch / upstream_5xx / network_error / unknown_error
    retryable: bool
    fallback_eligible: bool
    message: str


def classify_model_error(exc: Exception) -> ModelErrorClassification:
    """将模型调用异常归类为标准错误类型并判定是否可重试或触发降级。"""
    msg = str(exc)
    lower = msg.lower()
    if any(k in lower for k in ("401", "403", "invalid_api_key", "authentication", "unauthorized")):
        return ModelErrorClassification("auth_error", retryable=False, fallback_eligible=True, message=msg)
    if any(k in lower for k in ("429", "rate limit", "too many requests", "quota")):
        return ModelErrorClassification("rate_limit", retryable=True, fallback_eligible=True, message=msg)
    if any(k in lower for k in ("timeout", "timed out", "readtimeout", "connecttimeout")):
        return ModelErrorClassification("timeout", retryable=True, fallback_eligible=True, message=msg)
    if any(k in lower for k in ("context_length", "maximum context", "too many tokens", "context window")):
        return ModelErrorClassification("context_overflow", retryable=False, fallback_eligible=True, message=msg)
    if any(k in lower for k in ("tool", "function calling", "does not support tools")):
        return ModelErrorClassification("capability_mismatch", retryable=False, fallback_eligible=True, message=msg)
    if any(k in lower for k in ("500", "502", "503", "504", "overloaded", "internal server error")):
        return ModelErrorClassification("upstream_5xx", retryable=True, fallback_eligible=True, message=msg)
    if any(k in lower for k in ("connect", "dns", "network", "connection refused")):
        return ModelErrorClassification("network_error", retryable=True, fallback_eligible=True, message=msg)
    return ModelErrorClassification("unknown_error", retryable=False, fallback_eligible=True, message=msg)


def resolve_effective_credentials(db: Session, cfg: ModelConfig) -> tuple[str, str, dict[str, str]]:
    """解析模型实际生效的 (base_url, api_key, extra_headers)，优先模型自身，其次继承供应商。"""
    base_url = cfg.base_url
    enc_key = cfg.encrypted_api_key
    extra_headers: dict[str, str] = {}
    if cfg.provider_id:
        provider = db.get(ModelProvider, cfg.provider_id)
        if provider is None or provider.organization_id != cfg.organization_id or not provider.is_active:
            raise AppError(409, "MODEL_PROVIDER_DISABLED", "关联的模型供应商不可用")
        if provider:
            base_url = base_url or provider.base_url
            enc_key = enc_key or provider.encrypted_api_key
            extra_headers = dict(provider.extra_headers or {})
    api_key = decrypt_secret(enc_key) if enc_key else ""
    return base_url, api_key, extra_headers


def probe_models_endpoint(
    *,
    provider_type: str,
    base_url: str,
    api_key: str,
    extra_headers: dict[str, str],
    timeout_seconds: int,
) -> dict[str, Any]:
    """真实调用供应商 /models 接口进行连通性校验与模型发现。"""
    base = base_url.rstrip("/")
    headers = dict(extra_headers)
    if provider_type == "anthropic":
        url = f"{base}/models" if base.endswith("/v1") else f"{base}/v1/models"
        headers["x-api-key"] = api_key
        headers.setdefault("anthropic-version", "2023-06-01")
    else:
        url = f"{base}/models"
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        with build_guarded_client(timeout=min(timeout_seconds, 10)) as client:
            resp = client.get(url, headers=headers)
        if resp.status_code < 400:
            models: list[dict[str, Any]] = []
            try:
                payload = resp.json()
                raw_list = payload.get("data") if isinstance(payload, dict) else payload
                if isinstance(raw_list, list):
                    for item in raw_list[:200]:
                        if isinstance(item, dict) and item.get("id"):
                            models.append({"id": str(item["id"]), "owned_by": item.get("owned_by", "")})
            except Exception:  # noqa: BLE001
                models = []
            return {
                "ok": True,
                "status_code": resp.status_code,
                "models": models,
                "detail": f"连通性校验通过（发现 {len(models)} 个模型）",
            }
        cls = classify_model_error(RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}"))
        return {
            "ok": False,
            "status_code": resp.status_code,
            "models": [],
            "error_category": cls.category,
            "detail": f"模型端点返回 HTTP {resp.status_code}",
        }
    except Exception as exc:  # noqa: BLE001
        cls = classify_model_error(exc)
        return {
            "ok": False,
            "models": [],
            "error_category": cls.category,
            "detail": f"连通性测试失败：{exc}",
        }


def _brief_upstream_error(resp: Any) -> str:
    """提取简短脱敏的上游错误摘要（最多 160 字符），避免排查时丢失 4xx/5xx 根因。"""
    try:
        raw = (resp.text or "").strip().replace("\n", " ")
    except Exception:  # noqa: BLE001
        raw = ""
    return raw[:160]


def _build_chat_probe_request(
    provider_type: str, base_url: str, model_id: str, api_key: str, extra_headers: dict[str, str], mode: str
) -> tuple[str, dict[str, str], dict[str, Any]]:
    base = base_url.rstrip("/")
    headers = dict(extra_headers)
    if provider_type == "anthropic":
        url = f"{base}/messages" if base.endswith("/v1") else f"{base}/v1/messages"
        headers["x-api-key"] = api_key
        headers.setdefault("anthropic-version", "2023-06-01")
        body: dict[str, Any] = {"model": model_id, "max_tokens": 64, "messages": [{"role": "user", "content": "Return ping JSON or call ping tool"}]}
        if mode == "tool_calling":
            body["tools"] = [{"name": "probe_ping", "description": "健康检查探针工具", "input_schema": {"type": "object", "properties": {"ping": {"type": "string"}}, "required": ["ping"]}}]
        elif mode == "streaming":
            body["stream"] = True
        return url, headers, body
    url = f"{base}/chat/completions"
    headers["Authorization"] = f"Bearer {api_key}"
    prompt = "Call probe_ping tool with ping='ok'." if mode == "tool_calling" else ("Reply ok" if mode == "streaming" else 'Return a valid JSON object strictly like {"ok": true}.')
    body = {"model": model_id, "max_tokens": 64, "messages": [{"role": "user", "content": prompt}]}
    if mode == "tool_calling":
        body["tools"] = [{"type": "function", "function": {"name": "probe_ping", "description": "健康检查探针工具", "parameters": {"type": "object", "properties": {"ping": {"type": "string"}}, "required": ["ping"]}}}]
    elif mode == "streaming":
        body["stream"] = True
    else:
        body["response_format"] = {"type": "json_object"}
    return url, headers, body


def _stream_probe_call(client: Any, url: str, headers: dict[str, str], body: dict[str, Any], declared_supported: bool) -> dict[str, Any]:
    with client.stream("POST", url, headers=headers, json=body) as resp:
        if resp.status_code < 400:
            ctype = (resp.headers.get("content-type") or "").lower()
            has_sse = "text/event-stream" in ctype or any(ln.startswith("data:") for _, ln in zip(range(8), resp.iter_lines()))
            if has_sse:
                return {"ok": True, "supported": True, "verified": True, "stream_protocol": "sse", "status_code": resp.status_code, "detail": "streaming 实测探针通过"}
            return {"ok": True, "supported": declared_supported, "verified": False, "stream_protocol": "non_sse", "status_code": resp.status_code, "detail": "端点返回 HTTP 200 但非 text/event-stream，保留配置声明值"}
        resp.read()
        brief = _brief_upstream_error(resp)
        suffix = f"（{brief}）" if brief else ""
        if resp.status_code in {404, 405, 501}:
            return {"ok": False, "supported": declared_supported, "verified": False, "status_code": resp.status_code, "detail": f"端点未提供 streaming 探针接口（HTTP {resp.status_code}）{suffix}，保留配置声明值"}
        return {"ok": False, "supported": False, "verified": True, "status_code": resp.status_code, "detail": f"streaming 探针返回 HTTP {resp.status_code}{suffix}"}


def _probe_chat_capability(
    *,
    provider_type: str,
    base_url: str,
    model_id: str,
    api_key: str,
    extra_headers: dict[str, str],
    timeout_seconds: int,
    mode: str,
    declared_supported: bool,
) -> dict[str, Any]:
    """针对 chat 模型执行 Streaming / Tool Calling / Structured Output 实测探针。"""
    url, headers, body = _build_chat_probe_request(provider_type, base_url, model_id, api_key, extra_headers, mode)
    try:
        with build_guarded_client(timeout=min(timeout_seconds, 8)) as client:
            if mode == "streaming":
                return _stream_probe_call(client, url, headers, body, declared_supported)
            resp = client.post(url, headers=headers, json=body)
            if resp.status_code == 400 and provider_type != "anthropic" and mode == "structured_output":
                schema_body = {
                    **body,
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {"name": "probe_ping", "strict": True, "schema": {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False}},
                    },
                }
                retry_resp = client.post(url, headers=headers, json=schema_body)
                if retry_resp.status_code < 400:
                    resp = retry_resp
        if resp.status_code < 400:
            return {"ok": True, "supported": True, "verified": True, "status_code": resp.status_code, "detail": f"{mode} 实测探针通过"}
        brief = _brief_upstream_error(resp)
        suffix = f"（{brief}）" if brief else ""
        if resp.status_code in {404, 405, 501}:
            return {"ok": False, "supported": declared_supported, "verified": False, "status_code": resp.status_code, "detail": f"端点未提供 {mode} 对话探针接口（HTTP {resp.status_code}）{suffix}，保留配置声明值"}
        return {"ok": False, "supported": False, "verified": True, "status_code": resp.status_code, "detail": f"{mode} 探针返回 HTTP {resp.status_code}{suffix}"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "supported": declared_supported, "verified": False, "detail": f"{mode} 探针调用异常：{exc}"}


def _test_double_probe_result(cfg: ModelConfig, *, probe_mode: str = "all") -> dict[str, Any]:
    caps = {
        "connectivity": {"ok": True, "is_test_double": True, "detail": "受控测试替身模型就绪（非真实外部模型）"},
        "streaming": {"ok": bool(cfg.supports_streaming), "supported": bool(cfg.supports_streaming), "verified": True, "is_test_double": True, "detail": "受控测试替身声明流式输出能力"},
        "tool_calling": {"ok": bool(cfg.supports_tool_calling), "supported": bool(cfg.supports_tool_calling), "verified": True, "is_test_double": True, "detail": "受控测试替身声明 Tool Calling 能力"},
        "structured_output": {"ok": bool(cfg.supports_structured_output), "supported": bool(cfg.supports_structured_output), "verified": True, "is_test_double": True, "detail": "受控测试替身声明结构化输出能力"},
    }
    if probe_mode != "all":
        for k in list(caps.keys()):
            if k != probe_mode:
                caps[k] = {"skipped": True, "detail": f"本次仅探测 {probe_mode}"}
    overall_ok = True if probe_mode == "all" else bool(caps[probe_mode].get("ok"))
    return {"ok": overall_ok, "probe_mode": probe_mode, "is_test_double": True, **caps, "detail": "受控测试替身模型就绪（明确标记，非真实外部模型）"}


def _probe_rag_model(db: Session, cfg: ModelConfig) -> dict[str, Any]:
    """对 embedding 或 rerank 模型执行真实 /embeddings(/embed) 或 /rerank 合成探针，不从名称推测能力。"""
    from app.modules.knowledge.embedding import probe_embedding_model
    from app.modules.knowledge.model_lookup import ModelConfigRecord
    from app.modules.knowledge.reranking import probe_rerank_model

    base_url, api_key, extra_headers = resolve_effective_credentials(db, cfg)
    if not base_url and cfg.provider != "test_double":
        fail = {"ok": False, "error_category": "config_error", "detail": "缺少 Base URL 配置"}
        return {"ok": False, "error_category": "config_error", "connectivity": fail, "detail": "缺少 Base URL 配置"}

    # 将解析后的供应商继承配置组装为只读记录，避免明文密钥入日志
    from app.core.crypto import encrypt_secret

    record = ModelConfigRecord(
        id=cfg.id, organization_id=cfg.organization_id, provider_id=cfg.provider_id, name=cfg.name,
        provider=cfg.provider, model_kind=cfg.model_kind, base_url=base_url, model_id=cfg.model_id,
        encrypted_api_key=encrypt_secret(api_key) if api_key else "", masked_api_key=cfg.masked_api_key,
        extra_headers=extra_headers, timeout_seconds=cfg.timeout_seconds, max_retries=0,
        is_default=cfg.is_default, is_active=cfg.is_active,
    )
    probe = probe_embedding_model(record) if cfg.model_kind == "embedding" else probe_rerank_model(record)
    na = {"ok": False, "supported": False, "verified": True, "detail": f"模型类型为 {cfg.model_kind}，不适用对话能力探针"}
    conn_meta = {
        "ok": bool(probe.get("ok")), "protocol": probe.get("protocol", ""),
        "latency_ms": probe.get("latency_ms", 0.0), "request_id": probe.get("request_id", ""),
        "detail": probe.get("detail", ""),
    }
    result: dict[str, Any] = {
        "ok": conn_meta["ok"], "protocol": conn_meta["protocol"], "latency_ms": conn_meta["latency_ms"],
        "request_id": conn_meta["request_id"], "connectivity": conn_meta,
        "streaming": na, "tool_calling": na, "structured_output": na, "detail": conn_meta["detail"],
    }
    if cfg.model_kind == "embedding":
        result["embedding_probe"] = probe
        if probe.get("dimension"):
            result["dimension"] = probe["dimension"]
        if probe.get("fingerprint"):
            result["fingerprint"] = probe["fingerprint"]
    else:
        result["rerank_probe"] = probe
    if not probe.get("ok"):
        result["error_category"] = probe.get("error_category", "unknown_error")
    if probe.get("is_test_double"):
        result["is_test_double"] = True
    return result


def probe_model_capabilities(db: Session, cfg: ModelConfig, *, probe_mode: str = "all") -> dict[str, Any]:
    """执行连通性与分项能力探针（connectivity/streaming/tool_calling/structured_output/all）。"""
    if cfg.model_kind in {"embedding", "rerank"}:
        return {"probe_mode": probe_mode, **_probe_rag_model(db, cfg)}
    if cfg.provider == "test_double":
        return _test_double_probe_result(cfg, probe_mode=probe_mode)
    base_url, api_key, extra_headers = resolve_effective_credentials(db, cfg)
    skip = {"ok": False, "supported": False, "verified": False, "skipped": True, "detail": f"跳过（probe_mode={probe_mode}）"}
    if not base_url or not api_key:
        conn_fail = {"ok": False, "error_category": "auth_error", "detail": "缺少 Base URL 或 API Key"}
        return {"ok": False, "probe_mode": probe_mode, "error_category": "auth_error", "connectivity": conn_fail, "streaming": skip, "tool_calling": skip, "structured_output": skip, "detail": "缺少 Base URL 或 API Key"}

    common = dict(provider_type=cfg.provider, base_url=base_url, model_id=cfg.model_id, api_key=api_key, extra_headers=extra_headers, timeout_seconds=cfg.timeout_seconds)
    if probe_mode in {"streaming", "tool_calling", "structured_output"}:
        declared = {"streaming": cfg.supports_streaming, "tool_calling": cfg.supports_tool_calling, "structured_output": cfg.supports_structured_output}[probe_mode]
        cap_res = _probe_chat_capability(mode=probe_mode, declared_supported=declared, **common)
        caps = {"connectivity": skip, "streaming": skip, "tool_calling": skip, "structured_output": skip, probe_mode: cap_res}
        return {"ok": bool(cap_res.get("ok")), "probe_mode": probe_mode, **caps, "detail": cap_res.get("detail", "")}

    conn = probe_models_endpoint(provider_type=cfg.provider, base_url=base_url, api_key=api_key, extra_headers=extra_headers, timeout_seconds=cfg.timeout_seconds)
    if not conn.get("ok"):
        return {"ok": False, "probe_mode": probe_mode, "error_category": conn.get("error_category", "unknown_error"), "connectivity": conn, "streaming": skip, "tool_calling": skip, "structured_output": skip, "detail": conn.get("detail", "连通性测试失败")}
    if probe_mode == "connectivity":
        return {"ok": True, "probe_mode": probe_mode, "models": conn.get("models", []), "connectivity": conn, "streaming": skip, "tool_calling": skip, "structured_output": skip, "detail": conn.get("detail", "连通性校验通过")}

    stream_probe = _probe_chat_capability(mode="streaming", declared_supported=cfg.supports_streaming, **common)
    tool_probe = _probe_chat_capability(mode="tool_calling", declared_supported=cfg.supports_tool_calling, **common)
    struct_probe = _probe_chat_capability(mode="structured_output", declared_supported=cfg.supports_structured_output, **common)
    return {"ok": True, "probe_mode": probe_mode, "models": conn.get("models", []), "connectivity": conn, "streaming": stream_probe, "tool_calling": tool_probe, "structured_output": struct_probe, "detail": conn.get("detail", "连通性校验通过")}


def validate_model_capabilities(
    cfg: ModelConfig,
    *,
    require_tool_calling: bool = False,
    require_streaming: bool = False,
    require_structured_output: bool = False,
) -> None:
    """强制校验模型真实声明的能力，拒绝不满足运行要求的调用。"""
    if not cfg.is_active:
        raise AppError(400, "MODEL_DISABLED", f"模型 {cfg.name} 已停用")
    if cfg.model_kind != "chat":
        raise AppError(400, "MODEL_KIND_MISMATCH", f"模型 {cfg.name} 类型为 {cfg.model_kind}，不能用于对话执行")
    if require_tool_calling and not cfg.supports_tool_calling:
        raise AppError(
            400, "MODEL_NO_TOOL_CALLING", f"模型 {cfg.name} 未标记支持 Tool Calling，禁止用于需要工具的 Agent"
        )
    if require_streaming and not cfg.supports_streaming:
        raise AppError(400, "MODEL_NO_STREAMING", f"模型 {cfg.name} 未标记支持 Streaming 流式输出")
    if require_structured_output and not cfg.supports_structured_output:
        raise AppError(400, "MODEL_NO_STRUCTURED_OUTPUT", f"模型 {cfg.name} 未标记支持结构化输出")


def build_real_pydantic_model(db: Session, cfg: ModelConfig):
    """构建真实供应商对应的 Pydantic AI Model 实例（OpenAI Compatible / Anthropic）。"""
    base_url, api_key, headers = resolve_effective_credentials(db, cfg)
    if not api_key:
        raise AppError(400, "MODEL_API_KEY_MISSING", f"模型 {cfg.name} 未配置有效 API Key")
    http_client = build_guarded_async_client(timeout=cfg.timeout_seconds)
    if cfg.provider == "anthropic":
        client = AsyncAnthropic(api_key=api_key, base_url=base_url or None, default_headers=headers, http_client=http_client, max_retries=0)
        return AnthropicModel(cfg.model_id, provider=AnthropicProvider(anthropic_client=client))
    client = AsyncOpenAI(api_key=api_key, base_url=base_url or None, default_headers=headers, http_client=http_client, max_retries=0)
    return OpenAIChatModel(cfg.model_id, provider=OpenAIProvider(openai_client=client))


def record_model_usage(
    cfg: ModelConfig | None,
    *,
    input_tokens: int,
    output_tokens: int,
    usage_source: str,
) -> float:
    """记录供应商实报或本地估算 Token 用量（平台不计算模型单价或费用）。"""
    if cfg is None:
        return 0.0
    in_tok, out_tok = max(input_tokens, 0), max(output_tokens, 0)
    total = in_tok + out_tok
    if usage_source == "provider":
        cfg.total_input_tokens += in_tok
        cfg.total_output_tokens += out_tok
        cfg.total_tokens_used += total
    else:
        cfg.estimated_tokens_used += total
    return 0.0
