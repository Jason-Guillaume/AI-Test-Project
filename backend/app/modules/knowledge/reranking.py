"""Rerank 重排序模型适配器（接入统一 ModelConfig 契约，支持 API 与可选本地模型）。

协议兼容：Cohere / Jina / SiliconFlow / Xinference / vLLM / TEI 标准 `/rerank` HTTP 接口，
以及可选本地 `FlagEmbedding.FlagReranker`（按需动态加载）。
"""
from __future__ import annotations

import importlib
import logging
from dataclasses import dataclass
from typing import Sequence

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret
from app.core.errors import AppError
from app.modules.agents.models import ModelConfig
from app.modules.knowledge.chunking import tokenize_chinese_and_code

logger = logging.getLogger(__name__)


class RerankServiceError(AppError):
    """Rerank 模型调用异常。"""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(status_code, "RERANK_SERVICE_ERROR", message)


@dataclass(frozen=True)
class RerankOutput:
    """重排序结果（按文档原下标映射到重排得分）。"""

    scores_by_index: dict[int, float]
    model_name: str
    fallback_used: bool = False
    error_message: str = ""


def resolve_rerank_model_config(
    db: Session, *, organization_id: int, model_config_id: int | None
) -> ModelConfig | None:
    """按组织隔离解析 Rerank 模型配置。"""
    if model_config_id is None:
        return None
    cfg = db.scalar(
        select(ModelConfig).where(
            ModelConfig.id == model_config_id,
            ModelConfig.organization_id == organization_id,
            ModelConfig.is_active.is_(True),
        )
    )
    if cfg is None:
        raise AppError(404, "RERANK_MODEL_NOT_FOUND", f"未找到可用的 Rerank 模型配置 #{model_config_id}")
    return cfg


def _call_rerank_http_api(cfg: ModelConfig, query: str, documents: Sequence[str], top_n: int) -> dict[int, float]:
    """调用标准 `/rerank` HTTP 接口。"""
    if not cfg.base_url:
        raise RerankServiceError(f"Rerank 模型 [{cfg.name}] 缺少 base_url 配置", status_code=400)
    api_key = decrypt_secret(cfg.encrypted_api_key) if cfg.encrypted_api_key else ""
    base = cfg.base_url.rstrip("/")
    endpoint = base if base.endswith("/rerank") else f"{base}/rerank"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload = {
        "model": cfg.model_id,
        "query": query,
        "documents": list(documents),
        "top_n": min(top_n, len(documents)),
    }
    timeout = max(float(cfg.timeout_seconds or 20), 3.0)
    retries = max(int(cfg.max_retries or 0), 0)

    last_err: Exception | None = None
    resp: httpx.Response | None = None
    with httpx.Client(timeout=timeout, trust_env=False) as client:
        for _ in range(retries + 1):
            try:
                resp = client.post(endpoint, headers=headers, json=payload)
                if resp.status_code < 500:
                    break
                last_err = RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
            except httpx.HTTPError as exc:
                last_err = exc
                resp = None

    if resp is None:
        raise RerankServiceError(f"Rerank 模型 [{cfg.name}] 请求失败：{last_err}")
    if resp.status_code >= 400:
        raise RerankServiceError(
            f"Rerank 模型 [{cfg.name}] 返回异常 HTTP {resp.status_code}：{resp.text[:200]}"
        )
    try:
        body = resp.json()
        results = body.get("results") or body.get("data") or []
        scores: dict[int, float] = {}
        for item in results:
            idx = int(item["index"])
            score = float(item.get("relevance_score", item.get("score", 0.0)))
            scores[idx] = score
        return scores
    except Exception as exc:  # noqa: BLE001
        raise RerankServiceError(f"Rerank 模型 [{cfg.name}] 响应格式无效：{exc}") from exc


def _call_local_flag_reranker(cfg: ModelConfig, query: str, documents: Sequence[str]) -> dict[int, float]:
    """可选本地 FlagEmbedding Reranker 适配。"""
    try:
        mod = importlib.import_module("FlagEmbedding")
        reranker_cls = getattr(mod, "FlagReranker")
    except Exception as exc:  # noqa: BLE001
        raise RerankServiceError(
            "当前服务未安装可选本地依赖 FlagEmbedding，请改用远程 Rerank API", status_code=400
        ) from exc
    try:
        reranker = reranker_cls(cfg.model_id, use_fp16=False)
        pairs = [[query, doc] for doc in documents]
        raw_scores = reranker.compute_score(pairs, normalize=True)
        if isinstance(raw_scores, (int, float)):
            raw_scores = [float(raw_scores)]
        return {idx: float(score) for idx, score in enumerate(raw_scores)}
    except Exception as exc:  # noqa: BLE001
        raise RerankServiceError(f"本地 FlagReranker 推理失败：{exc}") from exc


def _lexical_cross_score(query: str, documents: Sequence[str]) -> dict[int, float]:
    """轻量本地交叉覆盖打分（仅在 test_double 或未配置外部 Rerank 模型时使用）。"""
    q_tokens = set(tokenize_chinese_and_code(query))
    q_lower = query.strip().lower()
    scores: dict[int, float] = {}
    for idx, doc in enumerate(documents):
        d_tokens = set(tokenize_chinese_and_code(doc))
        overlap = len(q_tokens & d_tokens) / max(len(q_tokens), 1) if q_tokens else 0.0
        exact = 0.25 if q_lower and q_lower in doc.lower() else 0.0
        scores[idx] = round(min(1.0, overlap * 0.75 + exact), 6)
    return scores


def rerank_documents(
    db: Session,
    *,
    organization_id: int,
    query: str,
    documents: Sequence[str],
    model_config_id: int | None = None,
    top_n: int = 10,
    allow_fallback: bool = True,
) -> RerankOutput:
    """对候选文档切片执行重排序；外部服务失败时按策略抛错或明确标记降级。"""
    if not documents:
        return RerankOutput(scores_by_index={}, model_name="none")

    cfg = resolve_rerank_model_config(db, organization_id=organization_id, model_config_id=model_config_id)
    if cfg is None or cfg.provider in {"test_double", "local_lexical"}:
        name = cfg.model_id if cfg is not None else "builtin-lexical-rerank"
        return RerankOutput(scores_by_index=_lexical_cross_score(query, documents), model_name=name)

    try:
        if cfg.provider == "local_flagembedding":
            scores = _call_local_flag_reranker(cfg, query, documents)
        else:
            scores = _call_rerank_http_api(cfg, query, documents, top_n=top_n)
        return RerankOutput(scores_by_index=scores, model_name=cfg.model_id)
    except RerankServiceError as exc:
        logger.warning("Rerank 模型 [%s] 调用失败：%s", cfg.name, exc.message)
        if not allow_fallback:
            raise
        return RerankOutput(
            scores_by_index={},
            model_name=cfg.model_id,
            fallback_used=True,
            error_message=exc.message,
        )
