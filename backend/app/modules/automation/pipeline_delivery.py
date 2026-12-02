"""流水线执行完成后的报告链接发布与飞书卡片去重投递/手动重发服务（CI-3 / CI-4）。"""
from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.crypto import decrypt_secret
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.automation.models import Pipeline, PipelineRun
from app.modules.notifications.feishu_sender import build_pipeline_feishu_card, send_feishu_card_message
from app.modules.notifications.models import NotificationChannel, NotificationDelivery
from app.modules.projects.models import Environment, Project
from app.modules.reports.models import AllureReportVersion, PublicReport, Report

logger = logging.getLogger(__name__)


def build_public_allure_url(share_token: str, version_id: int) -> str:
    """基于受控配置 PUBLIC_REPORT_BASE_URL / PUBLIC_APP_BASE_URL 拼装版本化 Allure 报告链接。"""
    rel = f"{settings.API_V1_PREFIX}/public/reports/{share_token}/allure/{version_id}/view/index.html"
    base = settings.effective_report_base_url
    return f"{base}{rel}" if base else rel


def build_run_detail_url(project_id: int, pipeline_id: int, run_id: int) -> str:
    base = (settings.PUBLIC_APP_BASE_URL or "").strip().rstrip("/")
    rel = f"/projects/{project_id}/pipelines?pipelineId={pipeline_id}&runId={run_id}"
    return f"{base}{rel}" if base else ""


def ensure_run_public_share(db: Session, *, pipe: Pipeline, p_run: PipelineRun, report: Report) -> PublicReport | None:
    """为已发布 Allure 报告的流水线运行创建或复用有时效的只读分享令牌。"""
    if p_run.report_share_id:
        existing = db.get(PublicReport, p_run.report_share_id)
        if existing is not None and existing.revoked_at is None and existing.expires_at > datetime.now(UTC):
            return existing
    ttl_hours = int(pipe.report_share_ttl_hours or settings.DEFAULT_REPORT_SHARE_TTL_HOURS or 168)
    pub = PublicReport(
        report_id=report.id,
        share_token=secrets.token_urlsafe(32),
        expires_at=datetime.now(UTC) + timedelta(hours=max(1, ttl_hours)),
        created_by=p_run.triggered_by,
    )
    db.add(pub)
    db.flush()
    p_run.report_share_id = pub.id
    return pub


def compose_run_feishu_card(db: Session, *, pipe: Pipeline, p_run: PipelineRun) -> tuple[dict[str, Any], str]:
    """基于持久化运行记录与权威统计组装脱敏飞书交互式卡片。"""
    project = db.get(Project, p_run.project_id)
    env_obj = db.get(Environment, p_run.environment_id) if p_run.environment_id else None
    allure_url = ""
    if p_run.allure_report_status == "published" and p_run.allure_version_id and p_run.report_share_id:
        pub = db.get(PublicReport, p_run.report_share_id)
        if pub is not None and pub.revoked_at is None and pub.expires_at > datetime.now(UTC):
            allure_url = build_public_allure_url(pub.share_token, p_run.allure_version_id)
    run_detail_url = build_run_detail_url(p_run.project_id, pipe.id, p_run.id)
    card = build_pipeline_feishu_card(
        project_name=project.name if project else f"Project #{p_run.project_id}",
        pipeline_name=pipe.name,
        environment_name=env_obj.name if env_obj else "",
        branch=p_run.branch,
        commit_sha=p_run.resolved_commit_sha or p_run.requested_commit_sha,
        run_id=p_run.id,
        trigger_source=p_run.trigger_source,
        duration_ms=p_run.duration_ms,
        pipeline_status=p_run.status,
        canonical_summary=p_run.canonical_summary_json or {},
        allure_report_url=allure_url,
        run_detail_url=run_detail_url,
        allure_report_status=p_run.allure_report_status,
        allure_report_error=p_run.allure_report_error,
        mention_all=bool(pipe.notify_mention_all),
    )
    return card, allure_url


def _resolve_channel_credentials(db: Session, pipe: Pipeline) -> tuple[int | None, str, str | None]:
    if pipe.notify_channel_id:
        ch = db.get(NotificationChannel, pipe.notify_channel_id)
        if ch is not None and ch.project_id == pipe.project_id and ch.is_enabled:
            url = decrypt_secret(ch.webhook_url_encrypted)
            secret = decrypt_secret(ch.signing_secret_encrypted) if ch.signing_secret_encrypted else None
            return ch.id, url, secret
    if pipe.notify_webhook_url and pipe.notify_webhook_url.strip():
        return None, pipe.notify_webhook_url.strip(), None
    return None, "", None


def deliver_pipeline_run_notification(
    db: Session,
    *,
    pipe: Pipeline,
    p_run: PipelineRun,
    client_override: Any = None,
) -> NotificationDelivery | None:
    """在报告持久化后按唯一 delivery_key 推送飞书卡片（去重、不抛异常阻断主流程）。"""
    allowed_events = set(pipe.notify_on_events or ["succeeded", "failed", "timed_out"])
    if p_run.status not in allowed_events:
        return None

    channel_id, webhook_url, signing_secret = _resolve_channel_credentials(db, pipe)
    if not webhook_url and not pipe.notify_channel_id:
        return None

    event_type = f"pipeline.{p_run.status}"
    delivery_key = f"feishu:run{p_run.id}:ch{channel_id or 0}:evt{event_type}"
    existing = db.scalar(select(NotificationDelivery).where(NotificationDelivery.delivery_key == delivery_key))
    if existing is not None and existing.status == "sent":
        return existing

    card, _ = compose_run_feishu_card(db, pipe=pipe, p_run=p_run)
    res = send_feishu_card_message(
        webhook_url=webhook_url,
        card_payload=card,
        signing_secret=signing_secret,
        client_override=client_override,
    )
    now = datetime.now(UTC)
    if existing is not None:
        existing.status = res.status
        existing.http_status = res.http_status
        existing.business_code = res.business_code
        existing.business_message = res.business_message
        existing.attempt_count = int(existing.attempt_count or 0) + res.attempt_count
        existing.error_message = res.error_message
        existing.payload_preview = res.payload_preview
        existing.payload_json = card
        existing.last_attempt_at = now
        db.commit()
        db.refresh(existing)
        return existing

    record = NotificationDelivery(
        project_id=p_run.project_id,
        channel_id=channel_id,
        pipeline_run_id=p_run.id,
        delivery_key=delivery_key,
        event_type=event_type,
        payload_preview=res.payload_preview,
        payload_json=card,
        status=res.status,
        http_status=res.http_status,
        business_code=res.business_code,
        business_message=res.business_message,
        attempt_count=res.attempt_count,
        error_message=res.error_message,
        last_attempt_at=now,
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


def resend_pipeline_delivery(
    db: Session,
    auth: AuthContext,
    project_id: int,
    delivery_id: int,
    *,
    client_override: Any = None,
) -> NotificationDelivery:
    """手动重发指定流水线通知记录（不重跑测试，直接复用已脱敏卡片或按运行记录重渲染）。"""
    require_project_role(db, auth, project_id, min_role="tester")
    rec = db.scalar(
        select(NotificationDelivery).where(
            NotificationDelivery.id == delivery_id,
            NotificationDelivery.project_id == project_id,
        )
    )
    if rec is None:
        raise AppError(404, "DELIVERY_NOT_FOUND", "通知投递记录不存在")

    webhook_url = ""
    signing_secret: str | None = None
    if rec.channel_id:
        ch = db.get(NotificationChannel, rec.channel_id)
        if ch is not None and ch.project_id == project_id:
            webhook_url = decrypt_secret(ch.webhook_url_encrypted)
            signing_secret = decrypt_secret(ch.signing_secret_encrypted) if ch.signing_secret_encrypted else None
    elif rec.pipeline_run_id:
        p_run = db.get(PipelineRun, rec.pipeline_run_id)
        pipe = db.get(Pipeline, p_run.pipeline_id) if p_run else None
        if pipe:
            _, webhook_url, signing_secret = _resolve_channel_credentials(db, pipe)

    card = rec.payload_json if isinstance(rec.payload_json, dict) and rec.payload_json else None
    if card is None and rec.pipeline_run_id:
        p_run = db.get(PipelineRun, rec.pipeline_run_id)
        pipe = db.get(Pipeline, p_run.pipeline_id) if p_run else None
        if p_run and pipe:
            card, _ = compose_run_feishu_card(db, pipe=pipe, p_run=p_run)
    if card is None:
        raise AppError(400, "EMPTY_DELIVERY_PAYLOAD", "该投递记录无可用卡片载荷")

    res = send_feishu_card_message(
        webhook_url=webhook_url,
        card_payload=card,
        signing_secret=signing_secret,
        client_override=client_override,
    )
    rec.status = res.status
    rec.http_status = res.http_status
    rec.business_code = res.business_code
    rec.business_message = res.business_message
    rec.attempt_count = int(rec.attempt_count or 0) + res.attempt_count
    rec.error_message = res.error_message
    rec.last_attempt_at = datetime.now(UTC)
    db.commit()
    db.refresh(rec)
    return rec


def find_prior_allure_history_dir(
    db: Session, *, project_id: int, pipeline_id: int, environment_id: int | None
) -> str | None:
    """查找同一 pipeline_id + environment_id 范围内最近一次已发布 Allure 版本的 extracted_rel_dir。"""
    stmt = (
        select(AllureReportVersion)
        .where(
            AllureReportVersion.project_id == project_id,
            AllureReportVersion.pipeline_id == pipeline_id,
            AllureReportVersion.source_type == "allure_static_bundle",
            AllureReportVersion.is_cleaned.is_(False),
        )
        .order_by(AllureReportVersion.id.desc())
    )
    if environment_id is not None:
        stmt = stmt.where(AllureReportVersion.environment_id == environment_id)
    else:
        stmt = stmt.where(AllureReportVersion.environment_id.is_(None))
    prev = db.scalar(stmt.limit(1))
    return prev.extracted_rel_dir if prev and prev.extracted_rel_dir else None
