"""模型管理中心：供应商管理、模型配置、能力检查、真实连通性测试、模型发现、路由降级与真实 Token/成本统计。

支持 OpenAI Compatible 与 Anthropic 原生协议，以及明确标记的受控 test_double 测试替身。
不开发模型评测、Benchmark 或 AI 质量评测中心。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.anthropic import AnthropicProvider
from pydantic_ai.providers.openai import OpenAIProvider
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import decrypt_secret, encrypt_secret, mask_secret
from app.core.deps import AuthContext, require_org_role
from app.core.errors import AppError
from app.modules.agents.models import ModelConfig, ModelProvider
from app.modules.system.service import record_audit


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


class ModelCenterService:
    """组织级模型供应商与模型配置治理服务。"""

    # ─── 供应商管理 ──────────────────────────────────────────────────────────

    @staticmethod
    def list_providers(db: Session, auth: AuthContext, organization_id: int) -> list[ModelProvider]:
        require_org_role(db, auth, organization_id, min_role="member")
        return list(
            db.scalars(
                select(ModelProvider)
                .where(ModelProvider.organization_id == organization_id)
                .order_by(ModelProvider.id.desc())
            ).all()
        )

    @staticmethod
    def create_provider(db: Session, auth: AuthContext, organization_id: int, data: dict[str, Any]) -> ModelProvider:
        require_org_role(db, auth, organization_id, min_role="admin")
        raw_key = str(data.pop("api_key", "") or "")
        enc = encrypt_secret(raw_key) if raw_key else ""
        masked = mask_secret(raw_key) if raw_key else "未配置"
        provider = ModelProvider(
            organization_id=organization_id,
            encrypted_api_key=enc,
            masked_api_key=masked,
            **data,
        )
        db.add(provider)
        db.flush()
        record_audit(
            db,
            action="model_provider.create",
            resource_type="model_provider",
            resource_id=provider.id,
            summary=f"新增模型供应商：{provider.name} ({provider.provider_type})",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=organization_id,
        )
        db.commit()
        db.refresh(provider)
        return provider

    @staticmethod
    def update_provider(
        db: Session, auth: AuthContext, organization_id: int, provider_id: int, data: dict[str, Any]
    ) -> ModelProvider:
        require_org_role(db, auth, organization_id, min_role="admin")
        provider = db.scalar(
            select(ModelProvider).where(
                ModelProvider.id == provider_id, ModelProvider.organization_id == organization_id
            )
        )
        if provider is None:
            raise AppError(404, "PROVIDER_NOT_FOUND", "模型供应商不存在")
        if "api_key" in data:
            raw_key = str(data.pop("api_key") or "")
            provider.encrypted_api_key = encrypt_secret(raw_key) if raw_key else ""
            provider.masked_api_key = mask_secret(raw_key) if raw_key else "未配置"
        for k, v in data.items():
            if v is not None:
                setattr(provider, k, v)
        db.commit()
        db.refresh(provider)
        return provider

    @staticmethod
    def discover_provider_models(
        db: Session, auth: AuthContext, organization_id: int, provider_id: int
    ) -> dict[str, Any]:
        """真实请求供应商模型列表接口，发现可用模型；失败如实返回 ok=False。"""
        require_org_role(db, auth, organization_id, min_role="admin")
        provider = db.scalar(
            select(ModelProvider).where(
                ModelProvider.id == provider_id, ModelProvider.organization_id == organization_id
            )
        )
        if provider is None:
            raise AppError(404, "PROVIDER_NOT_FOUND", "模型供应商不存在")
        if provider.provider_type == "test_double":
            return {
                "ok": True,
                "provider_type": "test_double",
                "models": [{"id": "test-double-chat", "object": "model", "is_test_double": True}],
                "detail": "受控测试替身供应商（非真实外部模型）",
            }
        if not provider.base_url or not provider.encrypted_api_key:
            return {"ok": False, "models": [], "error_category": "auth_error", "detail": "缺少 Base URL 或 API Key"}
        api_key = decrypt_secret(provider.encrypted_api_key)
        return ModelCenterService._probe_models_endpoint(
            provider_type=provider.provider_type,
            base_url=provider.base_url,
            api_key=api_key,
            extra_headers=provider.extra_headers or {},
            timeout_seconds=10,
        )

    # ─── 模型配置管理 ────────────────────────────────────────────────────────

    @staticmethod
    def list_models(
        db: Session, auth: AuthContext, organization_id: int, *, model_kind: str | None = None
    ) -> list[ModelConfig]:
        require_org_role(db, auth, organization_id, min_role="member")
        stmt = select(ModelConfig).where(ModelConfig.organization_id == organization_id)
        if model_kind:
            stmt = stmt.where(ModelConfig.model_kind == model_kind)
        return list(db.scalars(stmt.order_by(ModelConfig.id.desc())).all())

    @staticmethod
    def create_model(db: Session, auth: AuthContext, organization_id: int, data: dict[str, Any]) -> ModelConfig:
        require_org_role(db, auth, organization_id, min_role="admin")
        raw_key = str(data.pop("api_key", "") or "")
        provider_id = data.get("provider_id")
        if provider_id is not None:
            provider = db.scalar(
                select(ModelProvider).where(
                    ModelProvider.id == provider_id, ModelProvider.organization_id == organization_id
                )
            )
            if provider is None:
                raise AppError(404, "PROVIDER_NOT_FOUND", "关联的模型供应商不存在")
            if not data.get("base_url"):
                data["base_url"] = provider.base_url
            if not raw_key and provider.encrypted_api_key:
                enc = provider.encrypted_api_key
                masked = provider.masked_api_key
            else:
                enc = encrypt_secret(raw_key) if raw_key else ""
                masked = mask_secret(raw_key) if raw_key else "未配置"
        else:
            enc = encrypt_secret(raw_key) if raw_key else ""
            masked = mask_secret(raw_key) if raw_key else "未配置"

        # 同步 max_output_tokens 与 max_tokens 兼容字段
        if data.get("max_output_tokens") and not data.get("max_tokens"):
            data["max_tokens"] = data["max_output_tokens"]

        # Embedding / Rerank 模型默认不具备对话 Tool Calling 与 Streaming 能力
        if data.get("model_kind") in {"embedding", "rerank"}:
            data["supports_tool_calling"] = False
            data["supports_streaming"] = False

        if data.get("is_default"):
            existing_defaults = db.scalars(
                select(ModelConfig).where(
                    ModelConfig.organization_id == organization_id,
                    ModelConfig.model_kind == data.get("model_kind", "chat"),
                    ModelConfig.is_default.is_(True),
                )
            ).all()
            for item in existing_defaults:
                item.is_default = False

        cfg = ModelConfig(organization_id=organization_id, encrypted_api_key=enc, masked_api_key=masked, **data)
        db.add(cfg)
        db.flush()
        record_audit(
            db,
            action="model_config.create",
            resource_type="model_config",
            resource_id=cfg.id,
            summary=f"新增模型配置：{cfg.name} ({cfg.model_id}, {cfg.model_kind})",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=organization_id,
        )
        db.commit()
        db.refresh(cfg)
        return cfg

    @staticmethod
    def update_model(
        db: Session, auth: AuthContext, organization_id: int, model_id: int, data: dict[str, Any]
    ) -> ModelConfig:
        require_org_role(db, auth, organization_id, min_role="admin")
        cfg = db.scalar(
            select(ModelConfig).where(ModelConfig.id == model_id, ModelConfig.organization_id == organization_id)
        )
        if cfg is None:
            raise AppError(404, "MODEL_NOT_FOUND", "模型配置不存在")
        if "api_key" in data:
            raw_key = str(data.pop("api_key") or "")
            cfg.encrypted_api_key = encrypt_secret(raw_key) if raw_key else ""
            cfg.masked_api_key = mask_secret(raw_key) if raw_key else "未配置"
        if data.get("fallback_model_id") == cfg.id:
            raise AppError(400, "INVALID_FALLBACK", "降级模型不能指向自身")
        if data.get("is_default"):
            others = db.scalars(
                select(ModelConfig).where(
                    ModelConfig.organization_id == organization_id,
                    ModelConfig.model_kind == (data.get("model_kind") or cfg.model_kind),
                    ModelConfig.id != cfg.id,
                    ModelConfig.is_default.is_(True),
                )
            ).all()
            for o in others:
                o.is_default = False
        for k, v in data.items():
            if v is not None:
                setattr(cfg, k, v)
        db.commit()
        db.refresh(cfg)
        return cfg

    @staticmethod
    def toggle_model(
        db: Session, auth: AuthContext, organization_id: int, model_id: int, *, is_active: bool
    ) -> ModelConfig:
        return ModelCenterService.update_model(db, auth, organization_id, model_id, {"is_active": is_active})

    @staticmethod
    def resolve_effective_credentials(db: Session, cfg: ModelConfig) -> tuple[str, str, dict[str, str]]:
        """解析模型实际生效的 (base_url, api_key, extra_headers)，优先模型自身，其次继承供应商。"""
        base_url = cfg.base_url
        enc_key = cfg.encrypted_api_key
        extra_headers: dict[str, str] = {}
        if cfg.provider_id:
            provider = db.get(ModelProvider, cfg.provider_id)
            if provider:
                base_url = base_url or provider.base_url
                enc_key = enc_key or provider.encrypted_api_key
                extra_headers = dict(provider.extra_headers or {})
        api_key = decrypt_secret(enc_key) if enc_key else ""
        return base_url, api_key, extra_headers

    @staticmethod
    def _probe_models_endpoint(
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
            with httpx.Client(timeout=min(timeout_seconds, 10), trust_env=False) as client:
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

    @staticmethod
    def test_model_connectivity(
        db: Session, auth: AuthContext, organization_id: int, model_id: int
    ) -> dict[str, Any]:
        """真实连通性测试：必须真实调用供应商/模型接口，失败如实返回 ok=False。"""
        require_org_role(db, auth, organization_id, min_role="admin")
        cfg = db.scalar(
            select(ModelConfig).where(ModelConfig.id == model_id, ModelConfig.organization_id == organization_id)
        )
        if cfg is None:
            raise AppError(404, "MODEL_NOT_FOUND", "模型配置不存在")
        now = datetime.now(UTC)
        if cfg.provider == "test_double":
            cfg.last_tested_at = now
            cfg.last_health_status = "test_double"
            db.commit()
            return {
                "ok": True,
                "provider": "test_double",
                "is_test_double": True,
                "detail": "受控测试替身模型就绪（明确标记，非真实外部模型）",
            }
        base_url, api_key, extra_headers = ModelCenterService.resolve_effective_credentials(db, cfg)
        if not base_url or not api_key:
            cfg.last_tested_at = now
            cfg.last_health_status = "unhealthy"
            db.commit()
            return {
                "ok": False,
                "provider": cfg.provider,
                "error_category": "auth_error",
                "detail": "缺少 Base URL 或 API Key",
            }
        res = ModelCenterService._probe_models_endpoint(
            provider_type=cfg.provider,
            base_url=base_url,
            api_key=api_key,
            extra_headers=extra_headers,
            timeout_seconds=cfg.timeout_seconds,
        )
        cfg.last_tested_at = now
        cfg.last_health_status = "healthy" if res["ok"] else res.get("error_category", "unhealthy")
        db.commit()
        return {"provider": cfg.provider, "model_id": cfg.model_id, **res}

    # ─── 路由、降级链与能力校验 ──────────────────────────────────────────────

    @staticmethod
    def resolve_model_chain(
        db: Session,
        organization_id: int,
        *,
        explicit_model_id: int | None = None,
        agent_default_model_id: int | None = None,
        routing_tag: str | None = None,
        model_kind: str = "chat",
    ) -> list[ModelConfig]:
        """按优先级解析主模型及降级链（显式指定 > Agent 绑定 > 路由标签 > 组织默认）。"""
        primary: ModelConfig | None = None
        for candidate_id in (explicit_model_id, agent_default_model_id):
            if candidate_id:
                m = db.scalar(
                    select(ModelConfig).where(
                        ModelConfig.id == candidate_id,
                        ModelConfig.organization_id == organization_id,
                    )
                )
                if m is not None:
                    if not m.is_active:
                        raise AppError(400, "MODEL_DISABLED", f"模型 {m.name} 已停用")
                    primary = m
                    break

        if primary is None and routing_tag:
            candidates = db.scalars(
                select(ModelConfig).where(
                    ModelConfig.organization_id == organization_id,
                    ModelConfig.model_kind == model_kind,
                    ModelConfig.is_active.is_(True),
                )
            ).all()
            primary = next((c for c in candidates if routing_tag in (c.routing_tags or [])), None)

        if primary is None:
            primary = db.scalar(
                select(ModelConfig).where(
                    ModelConfig.organization_id == organization_id,
                    ModelConfig.model_kind == model_kind,
                    ModelConfig.is_active.is_(True),
                    ModelConfig.is_default.is_(True),
                )
            )

        if primary is None:
            return []

        chain: list[ModelConfig] = [primary]
        visited = {primary.id}
        curr = primary
        while curr.fallback_model_id and curr.fallback_model_id not in visited and len(chain) < 4:
            fb = db.scalar(
                select(ModelConfig).where(
                    ModelConfig.id == curr.fallback_model_id,
                    ModelConfig.organization_id == organization_id,
                    ModelConfig.is_active.is_(True),
                )
            )
            if fb is None:
                break
            chain.append(fb)
            visited.add(fb.id)
            curr = fb
        return chain

    @staticmethod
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

    @staticmethod
    def build_real_pydantic_model(db: Session, cfg: ModelConfig):
        """构建真实供应商对应的 Pydantic AI Model 实例（OpenAI Compatible / Anthropic）。"""
        base_url, api_key, _ = ModelCenterService.resolve_effective_credentials(db, cfg)
        if not api_key:
            raise AppError(400, "MODEL_API_KEY_MISSING", f"模型 {cfg.name} 未配置有效 API Key")
        if cfg.provider == "anthropic":
            provider = AnthropicProvider(api_key=api_key, base_url=base_url or None)
            return AnthropicModel(cfg.model_id, provider=provider)
        provider = OpenAIProvider(base_url=base_url or None, api_key=api_key)
        return OpenAIChatModel(cfg.model_id, provider=provider)

    @staticmethod
    def record_model_usage(
        cfg: ModelConfig | None,
        *,
        input_tokens: int,
        output_tokens: int,
        usage_source: str,
    ) -> float:
        """记录真实或估算 Token 消耗并计算成本；估算值单独统计，绝不冒充供应商真实消耗。"""
        if cfg is None:
            return 0.0
        total = max(input_tokens, 0) + max(output_tokens, 0)
        cost = round(
            (max(input_tokens, 0) / 1000.0) * cfg.input_price_per_1k
            + (max(output_tokens, 0) / 1000.0) * cfg.output_price_per_1k,
            6,
        )
        if usage_source == "provider":
            cfg.total_input_tokens += max(input_tokens, 0)
            cfg.total_output_tokens += max(output_tokens, 0)
            cfg.total_tokens_used += total
        else:
            cfg.estimated_tokens_used += total
        cfg.total_cost_usd = round(cfg.total_cost_usd + cost, 6)
        return cost
