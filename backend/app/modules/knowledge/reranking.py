"""Rerank 重排序模型适配器（统一模型中心接入、OpenAI/Cohere 与 TEI 双协议、真实能力探针）。

设计原则：
- 支持标准 `/rerank`（Cohere/Jina/SiliconFlow/Xinference/vLLM）与 Hugging Face TEI 原生 `/rerank`；
- 全程经 `app.core.outbound_http.build_guarded_client` 执行出站白名单与防 SSRF 校验；
- 严格校验返回下标范围、去重与有限数值，识别不完整或格式畸形响应；
- 未配置真实 Rerank 模型时明确标记 `skipped_unconfigured`，绝不以词面打分冒充真实重排成功；
- `test_double` 仅在隔离测试环境启用并显式标记 `lexical_fallback`。
"""
from __future__ import annotations

import importlib
import logging
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret
from app.core.errors import AppError
from app.core.outbound_http import BlockedDestinationError, build_guarded_client
from app.modules.knowledge.chunking import tokenize_chinese_and_code
from app.modules.knowledge.model_lookup import (
    ModelConfigRecord,
    get_active_model_config,
    get_org_default_model_config,
    is_test_environment,
)

logger = logging.getLogger(__name__)

_PROBE_QUERY = "payment callback signature verification"
_PROBE_DOCS = (
    "Payment callback must verify RSA2 signature and enforce idempotency.",
    "Office cafeteria menu updates every Monday morning.",
)


class RerankServiceError(AppError):
    """Rerank 模型调用、协议或响应校验异常。"""

    def __init__(self, message: str, status_code: int = 502, error_category: str = "upstream_error") -> None:
        super().__init__(status_code, "RERANK_SERVICE_ERROR", message)
        self.error_category = error_category


@dataclass(frozen=True)
class RerankOutput:
    """重排序结果与执行态诊断明细。"""

    scores_by_index: dict[int, float]
    model_name: str
    status: str  # succeeded / disabled / skipped_no_candidates / skipped_unconfigured / failed_degraded / failed_strict / lexical_fallback
    fallback_used: bool = False
    error_message: str = ""
    protocol: str = ""
    source: str = "unavailable"
    latency_ms: float = 0.0
    request_id: str = ""
    partial: bool = False
    returned_count: int = 0


def resolve_rerank_model_config(
    db: Session, *, organization_id: int, model_config_id: int | None
) -> ModelConfigRecord | None:
    """按组织隔离与 model_kind=='rerank' 解析显式指定的 Rerank 模型配置。"""
    if model_config_id is None:
        return None
    cfg = get_active_model_config(
        db, organization_id=organization_id, model_config_id=model_config_id, expected_kind="rerank"
    )
    if cfg is None:
        raise AppError(404, "RERANK_MODEL_NOT_FOUND", f"未找到可用的 Rerank 模型配置 #{model_config_id}")
    return cfg


def resolve_effective_rerank_model(
    db: Session,
    *,
    organization_id: int,
    override_model_id: int | None = None,
    kb_model_id: int | None = None,
) -> tuple[ModelConfigRecord | None, str]:
    """按优先级解析实际生效的 Rerank 模型：显式覆盖 > 知识库绑定 > 组织默认 > unavailable。"""
    if override_model_id is not None:
        return (
            resolve_rerank_model_config(db, organization_id=organization_id, model_config_id=override_model_id),
            "override",
        )
    if kb_model_id is not None:
        return (
            resolve_rerank_model_config(db, organization_id=organization_id, model_config_id=kb_model_id),
            "kb",
        )
    org_default = get_org_default_model_config(db, organization_id=organization_id, model_kind="rerank")
    if org_default is not None:
        return org_default, "org_default"
    return None, "unavailable"


def _classify_http_status(status_code: int) -> str:
    if status_code in {401, 403}:
        return "auth_error"
    if status_code == 429:
        return "rate_limit"
    if status_code == 404:
        return "endpoint_not_found"
    if status_code >= 500:
        return "upstream_5xx"
    return "client_error"


def _resolve_rerank_endpoint_and_protocol(cfg: ModelConfigRecord) -> tuple[str, str]:
    base = (cfg.base_url or "").strip().rstrip("/")
    if not base:
        raise RerankServiceError(f"Rerank 模型 [{cfg.name}] 缺少 base_url 配置", status_code=400, error_category="config_error")
    if cfg.provider == "tei":
        return (base if base.endswith("/rerank") else f"{base}/rerank"), "tei_rerank"
    lower = base.lower()
    if lower.endswith("/text-rerank"):
        return base, "dashscope_rerank"
    if lower.endswith("/reranks") or lower.endswith("/rerank"):
        return base, "standard_rerank"
    if lower.endswith("/compatible-api/v1"):
        return f"{base}/reranks", "standard_rerank"
    if lower.endswith("/compatible-mode/v1"):
        return f"{base[:-len('/compatible-mode/v1')]}/compatible-api/v1/reranks", "standard_rerank"
    if ("dashscope" in lower or "maas.aliyuncs.com" in lower) and lower.endswith("/api/v1"):
        return f"{base}/services/rerank/text-rerank/text-rerank", "dashscope_rerank"
    return f"{base}/rerank", "standard_rerank"


def _parse_and_validate_rerank_scores(
    body: Any, doc_count: int, cfg_name: str
) -> tuple[dict[int, float], bool]:
    raw_items: Any = body if isinstance(body, list) else (body.get("results") if isinstance(body, dict) else None)
    if raw_items is None and isinstance(body, dict):
        out = body.get("output")
        raw_items = out.get("results") if isinstance(out, dict) else body.get("data")
    if not isinstance(raw_items, list) or not raw_items:
        raise RerankServiceError(f"Rerank 模型 [{cfg_name}] 响应缺少有效结果数组", error_category="protocol_error")

    scores: dict[int, float] = {}
    for item in raw_items:
        if not isinstance(item, dict) or "index" not in item:
            raise RerankServiceError(f"Rerank 模型 [{cfg_name}] 结果项缺少 index 字段", error_category="protocol_error")
        idx = int(item["index"])
        if idx < 0 or idx >= doc_count:
            raise RerankServiceError(f"Rerank 模型 [{cfg_name}] 返回越界下标 {idx}（候选数 {doc_count}）", error_category="protocol_error")
        if idx in scores:
            raise RerankServiceError(f"Rerank 模型 [{cfg_name}] 返回重复下标 {idx}", error_category="protocol_error")
        raw_score = item.get("relevance_score", item.get("score"))
        if raw_score is None:
            raise RerankServiceError(f"Rerank 模型 [{cfg_name}] 结果项缺少分数字段", error_category="protocol_error")
        val = float(raw_score)
        if not math.isfinite(val):
            raise RerankServiceError(f"Rerank 模型 [{cfg_name}] 返回非有限分数（NaN/Inf）", error_category="protocol_error")
        scores[idx] = val
    return scores, len(scores) < doc_count


def _build_rerank_payload(protocol: str, cfg: ModelConfigRecord, query: str, documents: Sequence[str], top_n: int) -> dict[str, Any]:
    docs = list(documents)
    limit = min(top_n, len(docs))
    if protocol == "tei_rerank":
        return {"query": query, "texts": docs, "truncate": True, "raw_scores": False}
    if protocol == "dashscope_rerank":
        return {"model": cfg.model_id, "input": {"query": query, "documents": docs}, "parameters": {"top_n": limit, "return_documents": False}}
    return {"model": cfg.model_id, "query": query, "documents": docs, "top_n": limit}


def _call_rerank_http_api(
    cfg: ModelConfigRecord, query: str, documents: Sequence[str], top_n: int
) -> tuple[dict[int, float], str, str, bool]:
    """调用标准、百炼或 TEI 原生 Rerank HTTP 接口，全程受出站白名单保护。"""
    endpoint, protocol = _resolve_rerank_endpoint_and_protocol(cfg)
    api_key = decrypt_secret(cfg.encrypted_api_key) if cfg.encrypted_api_key else ""
    headers = {"Content-Type": "application/json", **cfg.extra_headers}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload = _build_rerank_payload(protocol, cfg, query, documents, top_n)
    timeout = max(float(cfg.timeout_seconds or 20), 3.0)
    retries = max(int(cfg.max_retries or 0), 0)
    last_err: Exception | None = None
    resp: httpx.Response | None = None

    with build_guarded_client(timeout=timeout) as client:
        for _ in range(retries + 1):
            try:
                resp = client.post(endpoint, headers=headers, json=payload)
                if resp.status_code == 404 and protocol == "standard_rerank" and endpoint.endswith("/rerank") and not (cfg.base_url or "").strip().rstrip("/").lower().endswith("/rerank"):
                    alt = client.post(f"{endpoint}s", headers=headers, json=payload)
                    if alt.status_code < 400:
                        resp = alt
                if resp.status_code < 500 and resp.status_code != 429:
                    break
                last_err = RuntimeError(f"HTTP {resp.status_code}")
            except BlockedDestinationError as exc:
                raise RerankServiceError(f"Rerank 端点被出站白名单拦截：{exc}", status_code=403, error_category="egress_blocked") from exc
            except httpx.TimeoutException as exc:
                last_err, resp = exc, None
            except httpx.HTTPError as exc:
                last_err, resp = exc, None

    if resp is None:
        cat = "timeout" if isinstance(last_err, httpx.TimeoutException) else "network_error"
        raise RerankServiceError(f"Rerank 模型 [{cfg.name}] 请求失败：{last_err}", error_category=cat)
    if resp.status_code >= 400:
        cat = _classify_http_status(resp.status_code)
        brief = (resp.text or "").strip().replace("\n", " ")[:160]
        suffix = f"（{brief}）" if brief else ""
        raise RerankServiceError(
            f"Rerank 模型 [{cfg.name}] 返回异常 HTTP {resp.status_code}{suffix}",
            status_code=502 if resp.status_code >= 500 else resp.status_code,
            error_category=cat,
        )
    try:
        body = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise RerankServiceError(f"Rerank 模型 [{cfg.name}] 返回非 JSON 响应：{exc}", error_category="protocol_error") from exc
    req_id = (resp.headers.get("x-request-id") or resp.headers.get("request-id") or (body.get("request_id") if isinstance(body, dict) else "") or "").strip()[:120]
    scores, partial = _parse_and_validate_rerank_scores(body, len(documents), cfg.name)
    return scores, protocol, req_id, partial


def _call_local_flag_reranker(cfg: ModelConfigRecord, query: str, documents: Sequence[str]) -> dict[int, float]:
    """可选本地 FlagEmbedding Reranker 适配。"""
    try:
        mod = importlib.import_module("FlagEmbedding")
        reranker_cls = getattr(mod, "FlagReranker")
    except Exception as exc:  # noqa: BLE001
        raise RerankServiceError(
            "当前服务未安装可选本地依赖 FlagEmbedding，请改用远程 Rerank API",
            status_code=400,
            error_category="dependency_missing",
        ) from exc
    try:
        reranker = reranker_cls(cfg.model_id, use_fp16=False)
        raw_scores = reranker.compute_score([[query, doc] for doc in documents], normalize=True)
        if isinstance(raw_scores, (int, float)):
            raw_scores = [float(raw_scores)]
        return {idx: float(score) for idx, score in enumerate(raw_scores)}
    except Exception as exc:  # noqa: BLE001
        raise RerankServiceError(f"本地 FlagReranker 推理失败：{exc}") from exc


def _lexical_cross_score(query: str, documents: Sequence[str]) -> dict[int, float]:
    """确定性词面打分（仅用于隔离测试环境的显式 test_double 模型，绝不伪装真实重排成功）。"""
    q_tokens = set(tokenize_chinese_and_code(query))
    q_lower = query.strip().lower()
    scores: dict[int, float] = {}
    for idx, doc in enumerate(documents):
        d_tokens = set(tokenize_chinese_and_code(doc))
        overlap = len(q_tokens & d_tokens) / max(len(q_tokens), 1) if q_tokens else 0.0
        exact = 0.25 if q_lower and q_lower in doc.lower() else 0.0
        scores[idx] = round(min(1.0, overlap * 0.75 + exact), 6)
    return scores


def rerank_documents_with_record(
    cfg: ModelConfigRecord | None,
    *,
    query: str,
    documents: Sequence[str],
    source: str = "unavailable",
    top_n: int = 10,
    allow_fallback: bool = True,
) -> RerankOutput:
    """对候选文档切片执行重排序；明确区分成功、未配置、无候选、词面兜底与降级失败。"""
    if not documents:
        return RerankOutput(scores_by_index={}, model_name="none", status="skipped_no_candidates", source=source)

    if cfg is None:
        return RerankOutput(
            scores_by_index={},
            model_name="",
            status="skipped_unconfigured",
            fallback_used=False,
            error_message="未配置可用的 Rerank 模型，保持 RRF 融合排序",
            protocol="none",
            source="unavailable",
        )

    t0 = time.perf_counter()
    if cfg.provider == "test_double":
        if not is_test_environment():
            raise RerankServiceError("test_double 仅允许在隔离测试环境使用", status_code=422, error_category="config_error")
        scores = _lexical_cross_score(query, documents)
        return RerankOutput(
            scores_by_index=scores,
            model_name=cfg.model_id,
            status="lexical_fallback",
            fallback_used=True,
            protocol="test_double_lexical",
            source=source,
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
            returned_count=len(scores),
        )

    try:
        if cfg.provider == "local_flagembedding":
            scores = _call_local_flag_reranker(cfg, query, documents)
            protocol, req_id, partial = "local_flagembedding", "", False
        else:
            scores, protocol, req_id, partial = _call_rerank_http_api(cfg, query, documents, top_n=top_n)
        return RerankOutput(
            scores_by_index=scores,
            model_name=cfg.model_id,
            status="succeeded",
            protocol=protocol,
            source=source,
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
            request_id=req_id,
            partial=partial,
            returned_count=len(scores),
        )
    except RerankServiceError as exc:
        logger.warning("Rerank 模型 [%s] 调用失败（category=%s）：%s", cfg.name, exc.error_category, exc.message)
        if not allow_fallback:
            raise
        return RerankOutput(
            scores_by_index={},
            model_name=cfg.model_id,
            status="failed_degraded",
            fallback_used=True,
            error_message=exc.message,
            protocol="error",
            source=source,
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
        )


def rerank_documents(
    db: Session,
    *,
    organization_id: int,
    query: str,
    documents: Sequence[str],
    model_config_id: int | None = None,
    kb_model_id: int | None = None,
    top_n: int = 10,
    allow_fallback: bool = True,
) -> RerankOutput:
    """统一重排入口：显式覆盖 > 知识库绑定 > 组织默认。"""
    cfg, source = resolve_effective_rerank_model(
        db, organization_id=organization_id, override_model_id=model_config_id, kb_model_id=kb_model_id
    )
    return rerank_documents_with_record(
        cfg, query=query, documents=documents, source=source, top_n=top_n, allow_fallback=allow_fallback
    )


def probe_rerank_model(cfg: ModelConfigRecord) -> dict[str, Any]:
    """向 Rerank 模型发起真实合成负载探针，校验索引、有限分数、排序语义与延迟。"""
    t0 = time.perf_counter()
    try:
        out = rerank_documents_with_record(
            cfg,
            query=_PROBE_QUERY,
            documents=_PROBE_DOCS,
            source="probe",
            top_n=2,
            allow_fallback=False,
        )
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        s0 = out.scores_by_index.get(0)
        s1 = out.scores_by_index.get(1)
        semantic_order_ok = (s0 is not None and s1 is not None and s0 >= s1)
        return {
            "ok": True,
            "verified": True,
            "status": "healthy" if cfg.provider != "test_double" else "test_double",
            "rerank_status": out.status,
            "protocol": out.protocol,
            "model_id": out.model_name,
            "returned_count": out.returned_count,
            "semantic_order_ok": semantic_order_ok,
            "request_id": out.request_id,
            "latency_ms": latency_ms,
            "is_test_double": cfg.provider == "test_double",
            "detail": f"Rerank 实测探针通过（protocol={out.protocol}, returned={out.returned_count}, {latency_ms}ms）",
        }
    except RerankServiceError as exc:
        return {
            "ok": False,
            "verified": True,
            "status": exc.error_category,
            "error_category": exc.error_category,
            "model_id": cfg.model_id,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            "detail": exc.message,
        }
