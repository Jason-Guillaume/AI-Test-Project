"""模型管理中心：供应商管理、模型配置、能力检查、真实连通性测试、模型发现、路由降级与真实 Token/成本统计。

支持 OpenAI Compatible 与 Anthropic 原生协议，以及明确标记的受控 test_double 测试替身。
不开发模型评测、Benchmark 或 AI 质量评测中心。
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.crypto import decrypt_secret, encrypt_secret, mask_secret
from app.core.deps import AuthContext, require_org_role
from app.core.errors import AppError
from app.modules.agents.model_probe import (
    ModelErrorClassification,
    build_real_pydantic_model,
    classify_model_error,
    probe_model_capabilities,
    probe_models_endpoint,
    record_model_usage,
    resolve_effective_credentials,
    validate_model_capabilities,
)
from app.modules.agents.models import ModelConfig, ModelProvider
from app.modules.system.service import record_audit

__all__ = ["ModelCenterService", "ModelErrorClassification", "classify_model_error"]


def _ensure_real_provider(provider_type: Any) -> None:
    if provider_type == "test_double" and settings.ENVIRONMENT != "test":
        raise AppError(422, "TEST_PROVIDER_DISABLED", "测试模型仅在隔离测试环境中可配置")


def _apply_optional_api_key(target: ModelProvider | ModelConfig, data: dict[str, Any]) -> None:
    """写后即掩码安全更新凭据：留空保留原密钥，仅显式 clear_api_key=True 时清空。"""
    clear_key = bool(data.pop("clear_api_key", False))
    raw_key = str(data.pop("api_key", "") or "").strip() if "api_key" in data else ""
    if raw_key:
        target.encrypted_api_key = encrypt_secret(raw_key)
        target.masked_api_key = mask_secret(raw_key)
    elif clear_key:
        target.encrypted_api_key = ""
        target.masked_api_key = "未配置"


class ModelCenterService:
    """组织级模型供应商与模型配置治理服务。"""

    # ─── 供应商管理 ──────────────────────────────────────────────────────────

    @staticmethod
    def list_providers(db: Session, auth: AuthContext, organization_id: int) -> list[ModelProvider]:
        require_org_role(db, auth, organization_id, min_role="member")
        return list(db.scalars(select(ModelProvider).where(ModelProvider.organization_id == organization_id).order_by(ModelProvider.id.desc())).all())

    @staticmethod
    def create_provider(db: Session, auth: AuthContext, organization_id: int, data: dict[str, Any]) -> ModelProvider:
        require_org_role(db, auth, organization_id, min_role="admin")
        _ensure_real_provider(data.get("provider_type"))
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
        record_audit(db, action="model_provider.create", resource_type="model_provider", resource_id=provider.id, summary=f"新增模型供应商：{provider.name} ({provider.provider_type})", actor_user_id=auth.user_id, actor_username=auth.username, organization_id=organization_id)
        db.commit()
        db.refresh(provider)
        return provider

    @staticmethod
    def rotate_provider_key(db: Session, auth: AuthContext, organization_id: int, provider_id: int, raw_key: str) -> ModelProvider:
        require_org_role(db, auth, organization_id, min_role="admin")
        cleaned = raw_key.strip()
        if not cleaned:
            raise AppError(422, "INVALID_API_KEY", "新 API Key 不能为空")
        provider = db.scalar(select(ModelProvider).where(ModelProvider.id == provider_id, ModelProvider.organization_id == organization_id))
        if provider is None:
            raise AppError(404, "PROVIDER_NOT_FOUND", "模型供应商不存在")
        provider.encrypted_api_key = encrypt_secret(cleaned)
        provider.masked_api_key = mask_secret(cleaned)
        record_audit(db, action="model_provider.rotate_key", resource_type="model_provider", resource_id=provider.id, summary=f"轮换供应商密钥：{provider.name} ({provider.masked_api_key})", actor_user_id=auth.user_id, actor_username=auth.username, organization_id=organization_id)
        db.commit()
        db.refresh(provider)
        return provider

    @staticmethod
    def update_provider(
        db: Session, auth: AuthContext, organization_id: int, provider_id: int, data: dict[str, Any]
    ) -> ModelProvider:
        require_org_role(db, auth, organization_id, min_role="admin")
        _ensure_real_provider(data.get("provider_type"))
        provider = db.scalar(
            select(ModelProvider).where(
                ModelProvider.id == provider_id, ModelProvider.organization_id == organization_id
            )
        )
        if provider is None:
            raise AppError(404, "PROVIDER_NOT_FOUND", "模型供应商不存在")
        _apply_optional_api_key(provider, data)
        for k, v in data.items():
            if v is not None:
                setattr(provider, k, v)
        db.commit()
        db.refresh(provider)
        return provider

    @staticmethod
    def discover_provider_models(db: Session, auth: AuthContext, organization_id: int, provider_id: int) -> dict[str, Any]:
        """真实请求供应商模型列表接口，发现可用模型；失败如实返回 ok=False。"""
        require_org_role(db, auth, organization_id, min_role="admin")
        provider = db.scalar(select(ModelProvider).where(ModelProvider.id == provider_id, ModelProvider.organization_id == organization_id))
        if provider is None:
            raise AppError(404, "PROVIDER_NOT_FOUND", "模型供应商不存在")
        if provider.provider_type == "test_double":
            _ensure_real_provider(provider.provider_type)
            return {"ok": True, "provider_type": "test_double", "models": [{"id": "test-double-chat", "object": "model", "is_test_double": True}], "detail": "受控测试替身供应商（非真实外部模型）"}
        if not provider.base_url or not provider.encrypted_api_key:
            return {"ok": False, "models": [], "error_category": "auth_error", "detail": "缺少 Base URL 或 API Key"}
        api_key = decrypt_secret(provider.encrypted_api_key)
        return probe_models_endpoint(provider_type=provider.provider_type, base_url=provider.base_url, api_key=api_key, extra_headers=provider.extra_headers or {}, timeout_seconds=10)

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
        _ensure_real_provider(data.get("provider"))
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
                enc, masked = provider.encrypted_api_key, provider.masked_api_key
            else:
                enc = encrypt_secret(raw_key) if raw_key else ""
                masked = mask_secret(raw_key) if raw_key else "未配置"
        else:
            enc = encrypt_secret(raw_key) if raw_key else ""
            masked = mask_secret(raw_key) if raw_key else "未配置"

        if data.get("max_output_tokens") and not data.get("max_tokens"):
            data["max_tokens"] = data["max_output_tokens"]
        if data.get("model_kind") in {"embedding", "rerank"}:
            data["supports_tool_calling"] = False
            data["supports_streaming"] = False
            data["supports_structured_output"] = False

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
        record_audit(db, action="model_config.create", resource_type="model_config", resource_id=cfg.id, summary=f"新增模型配置：{cfg.name} ({cfg.model_id}, {cfg.model_kind})", actor_user_id=auth.user_id, actor_username=auth.username, organization_id=organization_id)
        db.commit()
        db.refresh(cfg)
        return cfg

    @staticmethod
    def rotate_model_key(db: Session, auth: AuthContext, organization_id: int, model_id: int, raw_key: str) -> ModelConfig:
        require_org_role(db, auth, organization_id, min_role="admin")
        cleaned = raw_key.strip()
        if not cleaned:
            raise AppError(422, "INVALID_API_KEY", "新 API Key 不能为空")
        cfg = db.scalar(select(ModelConfig).where(ModelConfig.id == model_id, ModelConfig.organization_id == organization_id))
        if cfg is None:
            raise AppError(404, "MODEL_NOT_FOUND", "模型配置不存在")
        cfg.encrypted_api_key = encrypt_secret(cleaned)
        cfg.masked_api_key = mask_secret(cleaned)
        record_audit(db, action="model_config.rotate_key", resource_type="model_config", resource_id=cfg.id, summary=f"轮换模型密钥：{cfg.name} ({cfg.masked_api_key})", actor_user_id=auth.user_id, actor_username=auth.username, organization_id=organization_id)
        db.commit()
        db.refresh(cfg)
        return cfg

    @staticmethod
    def update_model(
        db: Session, auth: AuthContext, organization_id: int, model_id: int, data: dict[str, Any]
    ) -> ModelConfig:
        require_org_role(db, auth, organization_id, min_role="admin")
        _ensure_real_provider(data.get("provider"))
        cfg = db.scalar(
            select(ModelConfig).where(ModelConfig.id == model_id, ModelConfig.organization_id == organization_id)
        )
        if cfg is None:
            raise AppError(404, "MODEL_NOT_FOUND", "模型配置不存在")
        _apply_optional_api_key(cfg, data)
        if data.get("model_kind") in {"embedding", "rerank"}:
            data["supports_tool_calling"] = False
            data["supports_streaming"] = False
            data["supports_structured_output"] = False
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
    def test_model_connectivity(
        db: Session, auth: AuthContext, organization_id: int, model_id: int, *, probe_mode: str = "all"
    ) -> dict[str, Any]:
        """分项结构化探针（connectivity/streaming/tool_calling/structured_output/all），结果持久化至 capability_probe_json。"""
        require_org_role(db, auth, organization_id, min_role="admin")
        cfg = db.scalar(select(ModelConfig).where(ModelConfig.id == model_id, ModelConfig.organization_id == organization_id))
        if cfg is None:
            raise AppError(404, "MODEL_NOT_FOUND", "模型配置不存在")
        now = datetime.now(UTC)
        _ensure_real_provider(cfg.provider)
        res = probe_model_capabilities(db, cfg, probe_mode=probe_mode)
        prev = dict(cfg.capability_probe_json or {})
        probe_record: dict[str, Any] = {
            **prev,
            "probed_at": now.isoformat(),
            "probe_mode": probe_mode,
            "model_kind": cfg.model_kind,
            "model_id": cfg.model_id,
            "protocol": res.get("protocol", prev.get("protocol", "")),
            "latency_ms": res.get("latency_ms", prev.get("latency_ms")),
            "request_id": res.get("request_id", prev.get("request_id", "")),
        }
        for cap_key in ("connectivity", "streaming", "tool_calling", "structured_output"):
            cap_val = res.get(cap_key)
            if isinstance(cap_val, dict) and (not cap_val.get("skipped") or cap_key not in prev):
                probe_record[cap_key] = cap_val
        for extra_key in ("embedding_probe", "dimension", "fingerprint", "rerank_probe"):
            if extra_key in res:
                probe_record[extra_key] = res[extra_key]
        cfg.capability_probe_json = probe_record
        cfg.last_tested_at = now
        if cfg.provider == "test_double":
            cfg.last_health_status = "test_double"
        elif probe_mode in {"connectivity", "all"}:
            cfg.last_health_status = "healthy" if res["ok"] else str(res.get("error_category", "unhealthy"))[:32]
        elif res.get("ok") and cfg.last_health_status == "unknown":
            cfg.last_health_status = "healthy"
        db.commit()
        return {"provider": cfg.provider, "model_kind": cfg.model_kind, "model_id": cfg.model_id, "capability_probe": probe_record, **res}

    # ─── 路由、降级链与委托方法 ──────────────────────────────────────────────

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
        eligible = select(ModelConfig).where(
            ModelConfig.organization_id == organization_id, ModelConfig.model_kind == model_kind,
        )
        if settings.ENVIRONMENT != "test":
            eligible = eligible.where(ModelConfig.provider != "test_double")
        primary: ModelConfig | None = None
        for candidate_id in (explicit_model_id, agent_default_model_id):
            if candidate_id:
                m = db.scalar(
                    eligible.where(ModelConfig.id == candidate_id)
                )
                if m is not None:
                    if not m.is_active:
                        raise AppError(400, "MODEL_DISABLED", f"模型 {m.name} 已停用")
                    primary = m
                    break

        if primary is None and routing_tag:
            candidates = db.scalars(
                eligible.where(ModelConfig.is_active.is_(True)).order_by((ModelConfig.provider == "test_double").asc(), ModelConfig.is_default.desc(), ModelConfig.id.asc())
            ).all()
            primary = next((c for c in candidates if routing_tag in (c.routing_tags or [])), None)

        if primary is None:
            primary = db.scalar(
                eligible.where(ModelConfig.is_active.is_(True), ModelConfig.is_default.is_(True))
            )
        if primary is None:
            return []

        chain: list[ModelConfig] = [primary]
        visited = {primary.id}
        curr = primary
        while curr.fallback_model_id and curr.fallback_model_id not in visited and len(chain) < 4:
            fb = db.scalar(eligible.where(ModelConfig.id == curr.fallback_model_id, ModelConfig.is_active.is_(True)))
            if fb is None:
                break
            chain.append(fb)
            visited.add(fb.id)
            curr = fb
        return chain

    @staticmethod
    def resolve_role_model_chain(
        db: Session,
        organization_id: int,
        *,
        role: str,
        team_snapshot: dict[str, Any] | None = None,
        explicit_model_id: int | None = None,
        agent_default_model_id: int | None = None,
        routing_tag: str | None = None,
    ) -> list[ModelConfig]:
        """按五级优先级解析角色模型降级链：显式指定 > 团队角色策略 > Agent默认 > 路由标签 > 组织默认。"""
        policies = (team_snapshot or {}).get("role_model_policies_json") or (team_snapshot or {}).get("role_model_policies") or {}
        role_policy = policies.get(role) if isinstance(policies, dict) else None
        team_model_id: int | None = None
        team_tag = routing_tag
        if isinstance(role_policy, dict):
            raw_mid = role_policy.get("model_id")
            if isinstance(raw_mid, int):
                team_model_id = raw_mid
            if not team_tag and isinstance(role_policy.get("routing_tag"), str):
                team_tag = role_policy["routing_tag"]
        elif isinstance(role_policy, int):
            team_model_id = role_policy
        return ModelCenterService.resolve_model_chain(
            db,
            organization_id,
            explicit_model_id=explicit_model_id or team_model_id,
            agent_default_model_id=agent_default_model_id,
            routing_tag=team_tag,
        )

    resolve_effective_credentials = staticmethod(resolve_effective_credentials)
    validate_model_capabilities = staticmethod(validate_model_capabilities)
    build_real_pydantic_model = staticmethod(build_real_pydantic_model)
    record_model_usage = staticmethod(record_model_usage)
