"""Embedding 模型适配器（接入统一 ModelConfig 契约，支持 API 与可选本地模型）。

设计原则：
- 优先使用 OpenAI-Compatible `/embeddings` HTTP API，不强制在主服务安装 PyTorch；
- 可选支持本地 `FlagEmbedding`（按需动态加载）；
- 严禁将外部模型调用失败伪装为成功：配置了外部模型时，网络/鉴权/超时/维度异常一律抛出明确错误；
- 仅在未绑定外部模型或显式指定 `test_double` 时，提供确定性轻量语义特征向量用于离线开发与测试。
"""
from __future__ import annotations

import hashlib
import importlib
import math
from dataclasses import dataclass
from typing import Sequence

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret
from app.core.errors import AppError
from app.modules.agents.models import ModelConfig
from app.modules.knowledge.chunking import tokenize_chinese_and_code


class EmbeddingServiceError(AppError):
    """Embedding 模型调用或配置异常。"""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(status_code, "EMBEDDING_SERVICE_ERROR", message)


@dataclass(frozen=True)
class EmbeddingResult:
    """批量向量化输出结果。"""

    vectors: list[list[float]]
    dimension: int
    model_name: str
    provider: str


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return vec
    return [v / norm for v in vec]


def _deterministic_feature_vector(text: str, dim: int = 256) -> list[float]:
    """生成确定性稠密语义特征向量（基于 jieba 词元 + 中文双字 n-gram 签名投影并 L2 归一化）。

    仅用于 `test_double` 或未配置外部 Embedding 模型时的离线默认模式。
    """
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
        idx = h1 % dim
        sign = 1.0 if (h2 & 1) == 0 else -1.0
        vec[idx] += sign * weight
    return _l2_normalize(vec)


def resolve_embedding_model_config(
    db: Session, *, organization_id: int, model_config_id: int | None
) -> ModelConfig | None:
    """按组织边界解析 Embedding 模型配置（防跨组织越权引用模型）。"""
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
        raise AppError(404, "EMBEDDING_MODEL_NOT_FOUND", f"未找到可用的 Embedding 模型配置 #{model_config_id}")
    return cfg


def _call_openai_compatible_embeddings(
    cfg: ModelConfig, texts: Sequence[str], *, batch_size: int = 32
) -> EmbeddingResult:
    """调用 OpenAI-Compatible `/embeddings` 协议接口（支持 OpenAI/DashScope/SiliconFlow/Ollama/vLLM/TEI）。"""
    if not cfg.base_url:
        raise EmbeddingServiceError(f"Embedding 模型 [{cfg.name}] 缺少 base_url 配置", status_code=400)
    api_key = decrypt_secret(cfg.encrypted_api_key) if cfg.encrypted_api_key else ""
    endpoint = f"{cfg.base_url.rstrip('/')}/embeddings"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    all_vectors: list[list[float]] = []
    timeout = max(float(cfg.timeout_seconds or 30), 3.0)
    retries = max(int(cfg.max_retries or 0), 0)

    with httpx.Client(timeout=timeout, trust_env=False) as client:
        for start in range(0, len(texts), batch_size):
            batch = list(texts[start : start + batch_size])
            payload = {"model": cfg.model_id, "input": batch}
            last_err: Exception | None = None
            resp: httpx.Response | None = None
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
                raise EmbeddingServiceError(f"Embedding 模型 [{cfg.name}] 请求失败：{last_err}")
            if resp.status_code >= 400:
                raise EmbeddingServiceError(
                    f"Embedding 模型 [{cfg.name}] 返回异常 HTTP {resp.status_code}：{resp.text[:200]}"
                )
            try:
                body = resp.json()
                data_items = sorted(body["data"], key=lambda x: x.get("index", 0))
                batch_vecs = [[float(v) for v in item["embedding"]] for item in data_items]
            except Exception as exc:  # noqa: BLE001
                raise EmbeddingServiceError(f"Embedding 模型 [{cfg.name}] 响应格式无效：{exc}") from exc
            if len(batch_vecs) != len(batch):
                raise EmbeddingServiceError(
                    f"Embedding 模型 [{cfg.name}] 返回向量数量不匹配（期望 {len(batch)}，实际 {len(batch_vecs)}）"
                )
            all_vectors.extend(batch_vecs)

    dim = len(all_vectors[0]) if all_vectors else 0
    if dim <= 0 or any(len(v) != dim for v in all_vectors):
        raise EmbeddingServiceError(f"Embedding 模型 [{cfg.name}] 返回向量维度不一致或为空")
    return EmbeddingResult(vectors=all_vectors, dimension=dim, model_name=cfg.model_id, provider=cfg.provider)


def _call_local_flagembedding(cfg: ModelConfig, texts: Sequence[str]) -> EmbeddingResult:
    """可选本地 FlagEmbedding 模型适配（未安装重型依赖时给出明确提示）。"""
    try:
        mod = importlib.import_module("FlagEmbedding")
        flag_cls = getattr(mod, "BGEM3FlagModel", None) or getattr(mod, "FlagModel")
    except Exception as exc:  # noqa: BLE001
        raise EmbeddingServiceError(
            "当前服务未安装可选本地依赖 FlagEmbedding，请改用远程 Embedding API 或手动安装 FlagEmbedding",
            status_code=400,
        ) from exc
    try:
        model = flag_cls(cfg.model_id, use_fp16=False)
        encoded = model.encode(list(texts))
        raw_vecs = encoded["dense_vecs"] if isinstance(encoded, dict) else encoded
        vectors = [[float(x) for x in row] for row in raw_vecs]
    except Exception as exc:  # noqa: BLE001
        raise EmbeddingServiceError(f"本地 FlagEmbedding 推理失败：{exc}") from exc
    dim = len(vectors[0]) if vectors else 0
    return EmbeddingResult(vectors=vectors, dimension=dim, model_name=cfg.model_id, provider="local_flagembedding")


def embed_texts(
    db: Session,
    *,
    organization_id: int,
    texts: Sequence[str],
    model_config_id: int | None = None,
    default_dim: int = 256,
) -> EmbeddingResult:
    """统一文本向量化入口。"""
    if not texts:
        return EmbeddingResult(vectors=[], dimension=default_dim, model_name="none", provider="none")

    cfg = resolve_embedding_model_config(db, organization_id=organization_id, model_config_id=model_config_id)
    if cfg is None or cfg.provider in {"test_double", "local_hash"}:
        model_label = cfg.model_id if cfg is not None else f"builtin-hash-{default_dim}d"
        vectors = [_deterministic_feature_vector(t, dim=default_dim) for t in texts]
        return EmbeddingResult(vectors=vectors, dimension=default_dim, model_name=model_label, provider="local_hash")

    if cfg.provider == "local_flagembedding":
        return _call_local_flagembedding(cfg, texts)

    return _call_openai_compatible_embeddings(cfg, texts)
