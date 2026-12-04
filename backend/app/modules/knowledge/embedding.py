"""Embedding 模型适配器（统一模型中心接入、受控出站 SSRF 防护、协议适配与真实能力探针）。

设计原则：
- 优先使用配置化的远程 OpenAI-Compatible `/embeddings` 或 Hugging Face TEI `/embed` 接口；
- 所有出站 HTTP 请求走 `app.core.outbound_http.build_guarded_client` 白名单与防 SSRF 校验；
- 严格校验返回向量条数、有限浮点值（拒绝 NaN/Inf）及一致维度；
- 默认未配置状态下明确返回 `vector_available=False`（keyword-only），绝不静默伪造哈希向量；
- `test_double` 严格限制在 `ENVIRONMENT == "test"` 且显式绑定对应模型配置时启用。
"""
from __future__ import annotations

import hashlib
import importlib
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.crypto import decrypt_secret
from app.core.errors import AppError
from app.core.outbound_http import BlockedDestinationError, build_guarded_client
from app.modules.knowledge.chunking import tokenize_chinese_and_code
from app.modules.knowledge.model_lookup import (
    ModelConfigRecord,
    compute_embedding_fingerprint,
    get_active_model_config,
    get_org_default_model_config,
    is_test_environment,
)

# 真实能力探针使用的安全合成短文本，绝不携带业务敏感数据
_PROBE_SYNTHETIC_TEXTS = ("rag embedding connectivity check", "knowledge retrieval health probe")


class EmbeddingServiceError(AppError):
    """Embedding 模型调用、协议或配置异常。"""

    def __init__(self, message: str, status_code: int = 502, error_category: str = "upstream_error") -> None:
        super().__init__(status_code, "EMBEDDING_SERVICE_ERROR", message)
        self.error_category = error_category


@dataclass(frozen=True)
class EmbeddingResult:
    """批量向量化输出结果（含配置指纹、脱敏请求追踪 ID 与耗时）。"""

    vectors: list[list[float]]
    dimension: int
    model_name: str
    provider: str
    vector_available: bool = True
    degraded_reason: str = ""
    fingerprint: str = ""
    protocol: str = ""
    source: str = "unavailable"
    model_config_id: int | None = None
    request_ids: tuple[str, ...] = ()
    latency_ms: float = 0.0


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return vec
    return [v / norm for v in vec]


def _deterministic_test_vector(text: str, dim: int = 256) -> list[float]:
    """生成确定性测试向量（仅在 ENVIRONMENT=='test' 且显式绑定 test_double 模型时使用）。"""
    vec = [0.0] * dim
    tokens = tokenize_chinese_and_code(text)
    features: list[tuple[str, float]] = [(tok, 1.5) for tok in tokens]
    compact = "".join(ch for ch in text.lower() if not ch.isspace())
    for i in range(max(0, len(compact) - 1)):
        features.append((compact[i : i + 2], 0.6))
    if not features:
        features.append((text.strip() or "empty", 1.0))
    for feat, weight in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        h1 = int.from_bytes(digest[:4], "little")
        h2 = int.from_bytes(digest[4:], "little")
        vec[h1 % dim] += (1.0 if (h2 & 1) == 0 else -1.0) * weight
    return _l2_normalize(vec)


def resolve_embedding_model_config(
    db: Session, *, organization_id: int, model_config_id: int | None
) -> ModelConfigRecord | None:
    """按组织边界与 model_kind=='embedding' 校验显式指定的 Embedding 模型配置。"""
    if model_config_id is None:
        return None
    cfg = get_active_model_config(
        db, organization_id=organization_id, model_config_id=model_config_id, expected_kind="embedding"
    )
    if cfg is None:
        raise AppError(404, "EMBEDDING_MODEL_NOT_FOUND", f"未找到可用的 Embedding 模型配置 #{model_config_id}")
    return cfg


def resolve_effective_embedding_model(
    db: Session | None,
    *,
    organization_id: int,
    override_model_id: int | None = None,
    kb_model_id: int | None = None,
) -> tuple[ModelConfigRecord | None, str]:
    """按优先级解析实际生效的 Embedding 模型：显式覆盖 > 知识库绑定 > 组织默认 > unavailable。"""
    if override_model_id is not None:
        return (
            resolve_embedding_model_config(db, organization_id=organization_id, model_config_id=override_model_id),  # type: ignore[arg-type]
            "override",
        )
    if kb_model_id is not None:
        return (
            resolve_embedding_model_config(db, organization_id=organization_id, model_config_id=kb_model_id),  # type: ignore[arg-type]
            "kb",
        )
    if db is None:
        patched = resolve_embedding_model_config(db, organization_id=organization_id, model_config_id=None)  # type: ignore[arg-type]
        return (patched, "override") if patched is not None else (None, "unavailable")
    org_default = get_org_default_model_config(db, organization_id=organization_id, model_kind="embedding")
    if org_default is not None:
        return org_default, "org_default"
    return None, "unavailable"


def _resolve_embedding_endpoint_and_protocol(cfg: ModelConfigRecord) -> tuple[str, str]:
    base = (cfg.base_url or "").strip().rstrip("/")
    if not base:
        raise EmbeddingServiceError(f"Embedding 模型 [{cfg.name}] 缺少 base_url 配置", status_code=400, error_category="config_error")
    if cfg.provider == "tei" or base.endswith("/embed"):
        endpoint = base if base.endswith("/embed") else f"{base}/embed"
        return endpoint, "tei_embed"
    endpoint = base if base.endswith("/embeddings") else f"{base}/embeddings"
    return endpoint, "openai_embeddings"


def _validate_vectors(vectors: list[list[float]], expected_count: int, cfg_name: str) -> int:
    if len(vectors) != expected_count:
        raise EmbeddingServiceError(
            f"Embedding 模型 [{cfg_name}] 返回向量数量不匹配（期望 {expected_count}，实际 {len(vectors)}）",
            error_category="protocol_error",
        )
    dim = len(vectors[0]) if vectors else 0
    if dim <= 0:
        raise EmbeddingServiceError(f"Embedding 模型 [{cfg_name}] 返回空向量", error_category="protocol_error")
    for vec in vectors:
        if len(vec) != dim:
            raise EmbeddingServiceError(f"Embedding 模型 [{cfg_name}] 返回向量维度不一致", error_category="dimension_mismatch")
        if any(not math.isfinite(v) for v in vec):
            raise EmbeddingServiceError(f"Embedding 模型 [{cfg_name}] 返回非有限数值（NaN/Inf）", error_category="protocol_error")
    return dim


def _classify_http_status(status_code: int) -> str:
    if status_code in {401, 403}:
        return "auth_error"
    if status_code == 429:
        return "rate_limit"
    if status_code >= 500:
        return "upstream_5xx"
    return "client_error"


def _parse_embedding_response(body: Any, protocol: str, cfg_name: str) -> list[list[float]]:
    try:
        if protocol == "tei_embed" and isinstance(body, list):
            return [[float(v) for v in row] for row in body]
        if isinstance(body, dict) and isinstance(body.get("data"), list):
            data_items = sorted(body["data"], key=lambda x: int(x.get("index", 0)))
            return [[float(v) for v in item["embedding"]] for item in data_items]
        raise ValueError("响应体缺少有效向量列表")
    except Exception as exc:  # noqa: BLE001
        raise EmbeddingServiceError(f"Embedding 模型 [{cfg_name}] 响应格式无效：{exc}", error_category="protocol_error") from exc


def _post_embedding_batch(
    client: httpx.Client,
    cfg: ModelConfigRecord,
    endpoint: str,
    protocol: str,
    headers: dict[str, str],
    batch: list[str],
    retries: int,
) -> tuple[list[list[float]], str]:
    payload: dict[str, Any] = (
        {"inputs": batch, "truncate": True}
        if protocol == "tei_embed"
        else {"model": cfg.model_id, "input": batch}
    )
    last_err: Exception | None = None
    resp: httpx.Response | None = None
    for _ in range(retries + 1):
        try:
            resp = client.post(endpoint, headers=headers, json=payload)
            if resp.status_code < 500 and resp.status_code != 429:
                break
            last_err = RuntimeError(f"HTTP {resp.status_code}")
        except BlockedDestinationError as exc:
            raise EmbeddingServiceError(f"Embedding 端点被出站白名单策略拦截：{exc}", status_code=403, error_category="egress_blocked") from exc
        except httpx.TimeoutException as exc:
            last_err = exc
            resp = None
        except httpx.HTTPError as exc:
            last_err = exc
            resp = None
    if resp is None:
        cat = "timeout" if isinstance(last_err, httpx.TimeoutException) else "network_error"
        raise EmbeddingServiceError(f"Embedding 模型 [{cfg.name}] 请求失败：{last_err}", error_category=cat)
    if resp.status_code >= 400:
        cat = _classify_http_status(resp.status_code)
        raise EmbeddingServiceError(
            f"Embedding 模型 [{cfg.name}] 返回异常 HTTP {resp.status_code}",
            status_code=502 if resp.status_code >= 500 else resp.status_code,
            error_category=cat,
        )
    req_id = (resp.headers.get("x-request-id") or resp.headers.get("request-id") or "").strip()[:120]
    vecs = _parse_embedding_response(resp.json(), protocol, cfg.name)
    _validate_vectors(vecs, len(batch), cfg.name)
    return vecs, req_id


def _call_http_embeddings(
    cfg: ModelConfigRecord, texts: Sequence[str], *, batch_size: int = 32, source: str = "kb"
) -> EmbeddingResult:
    """调用远程 Embedding HTTP 接口（OpenAI `/embeddings` 或 TEI `/embed`），全程经受控出站层。"""
    t0 = time.perf_counter()
    endpoint, protocol = _resolve_embedding_endpoint_and_protocol(cfg)
    api_key = decrypt_secret(cfg.encrypted_api_key) if cfg.encrypted_api_key else ""
    headers = {"Content-Type": "application/json", **cfg.extra_headers}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    all_vectors: list[list[float]] = []
    request_ids: list[str] = []
    timeout = max(float(cfg.timeout_seconds or 30), 3.0)
    retries = max(int(cfg.max_retries or 0), 0)

    with build_guarded_client(timeout=timeout) as client:
        for start in range(0, len(texts), batch_size):
            batch = list(texts[start : start + batch_size])
            batch_vecs, req_id = _post_embedding_batch(client, cfg, endpoint, protocol, headers, batch, retries)
            all_vectors.extend(batch_vecs)
            if req_id:
                request_ids.append(req_id)

    dim = _validate_vectors(all_vectors, len(texts), cfg.name)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    return EmbeddingResult(
        vectors=all_vectors,
        dimension=dim,
        model_name=cfg.model_id,
        provider=cfg.provider,
        vector_available=True,
        fingerprint=compute_embedding_fingerprint(cfg, dim),
        protocol=protocol,
        source=source,
        model_config_id=cfg.id,
        request_ids=tuple(request_ids),
        latency_ms=elapsed_ms,
    )


def _call_local_flagembedding(cfg: ModelConfigRecord, texts: Sequence[str], *, source: str) -> EmbeddingResult:
    """可选本地 FlagEmbedding 模型适配（未安装重型依赖时明确报错）。"""
    t0 = time.perf_counter()
    try:
        mod = importlib.import_module("FlagEmbedding")
        flag_cls = getattr(mod, "BGEM3FlagModel", None) or getattr(mod, "FlagModel")
    except Exception as exc:  # noqa: BLE001
        raise EmbeddingServiceError(
            "当前服务未安装可选本地依赖 FlagEmbedding，请改用远程 Embedding API",
            status_code=400,
            error_category="dependency_missing",
        ) from exc
    try:
        model = flag_cls(cfg.model_id, use_fp16=False)
        encoded = model.encode(list(texts))
        raw_vecs = encoded["dense_vecs"] if isinstance(encoded, dict) else encoded
        vectors = [[float(x) for x in row] for row in raw_vecs]
    except Exception as exc:  # noqa: BLE001
        raise EmbeddingServiceError(f"本地 FlagEmbedding 推理失败：{exc}") from exc
    dim = _validate_vectors(vectors, len(texts), cfg.name)
    return EmbeddingResult(
        vectors=vectors,
        dimension=dim,
        model_name=cfg.model_id,
        provider="local_flagembedding",
        fingerprint=compute_embedding_fingerprint(cfg, dim),
        protocol="local_flagembedding",
        source=source,
        model_config_id=cfg.id,
        latency_ms=round((time.perf_counter() - t0) * 1000, 2),
    )


def embed_texts_with_record(
    cfg: ModelConfigRecord | None,
    texts: Sequence[str],
    *,
    source: str = "unavailable",
    default_dim: int = 256,
) -> EmbeddingResult:
    """基于已解析的 ModelConfigRecord 执行向量化，未配置时明确返回 keyword-only 降级态。"""
    if not texts:
        return EmbeddingResult(vectors=[], dimension=0, model_name="none", provider="none", source=source)

    if cfg is None:
        return EmbeddingResult(
            vectors=[],
            dimension=0,
            model_name="unconfigured",
            provider="none",
            vector_available=False,
            degraded_reason="embedding_model_not_configured",
            protocol="none",
            source="unavailable",
        )

    if cfg.provider == "test_double":
        if not (is_test_environment() and settings.ENVIRONMENT == "test"):
            raise EmbeddingServiceError("test_double 仅允许在隔离测试环境使用", status_code=422, error_category="config_error")
        t0 = time.perf_counter()
        vectors = [_deterministic_test_vector(t, dim=default_dim) for t in texts]
        return EmbeddingResult(
            vectors=vectors,
            dimension=default_dim,
            model_name=cfg.model_id,
            provider="test_double",
            fingerprint=compute_embedding_fingerprint(cfg, default_dim),
            protocol="test_double",
            source=source,
            model_config_id=cfg.id,
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
        )

    if cfg.provider == "local_hash":
        raise EmbeddingServiceError("禁止使用 local_hash 伪语义向量，请配置真实 Embedding 模型", status_code=400, error_category="config_error")

    if cfg.provider == "local_flagembedding":
        return _call_local_flagembedding(cfg, texts, source=source)

    return _call_http_embeddings(cfg, texts, source=source)


def embed_texts(
    db: Session,
    *,
    organization_id: int,
    texts: Sequence[str],
    model_config_id: int | None = None,
    kb_model_id: int | None = None,
    default_dim: int = 256,
) -> EmbeddingResult:
    """统一文本向量化入口：支持显式覆盖 > 知识库绑定 > 组织默认解析。"""
    cfg, source = resolve_effective_embedding_model(
        db, organization_id=organization_id, override_model_id=model_config_id, kb_model_id=kb_model_id
    )
    return embed_texts_with_record(cfg, texts, source=source, default_dim=default_dim)


def probe_embedding_model(cfg: ModelConfigRecord) -> dict[str, Any]:
    """向 Embedding 模型发起真实合成负载探针，校验维度、有限值、条数与延迟。"""
    t0 = time.perf_counter()
    try:
        res = embed_texts_with_record(cfg, _PROBE_SYNTHETIC_TEXTS, source="probe", default_dim=256)
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        return {
            "ok": True,
            "verified": True,
            "status": "healthy" if cfg.provider != "test_double" else "test_double",
            "protocol": res.protocol,
            "model_id": res.model_name,
            "dimension": res.dimension,
            "vector_count": len(res.vectors),
            "fingerprint": res.fingerprint,
            "request_id": res.request_ids[0] if res.request_ids else "",
            "latency_ms": latency_ms,
            "is_test_double": cfg.provider == "test_double",
            "detail": f"Embedding 实测探针通过（protocol={res.protocol}, dim={res.dimension}, {latency_ms}ms）",
        }
    except EmbeddingServiceError as exc:
        return {
            "ok": False,
            "verified": True,
            "status": exc.error_category,
            "error_category": exc.error_category,
            "model_id": cfg.model_id,
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            "detail": exc.message,
        }
