"""受限加密执行快照管理与历史清单脱敏盘点服务（D0 / D1）。

职责边界：
1. 将包含完整敏感请求头/参数/请求体/环境变量的可执行快照认证加密后独立落库，与公开视图物理隔离；
2. 仅允许经组织、项目、运行、任务与用途严格鉴权的 Worker 在内存中解密，严禁将密文或明文返回任何普通 API；
3. 支持密钥轮换重加密与旧版明文/弱脱敏清单的无密文干跑盘点（不自动改写历史、不展示敏感值）。
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import CryptoKeyError, decrypt_payload, encrypt_payload, rotate_ciphertext
from app.core.errors import AppError
from app.core.redaction import MASK_PLACEHOLDER, collect_potential_secrets
from app.modules.execution.models import ExecutionSnapshot, Job, TestRun

EXEC_SNAPSHOT_SCHEMA = "exec-snapshot-v1"
ALLOWED_EXECUTION_PURPOSES = frozenset({"case_run_execution", "case_run_rerun"})


def create_execution_snapshot(
    db: Session,
    *,
    org_id: int,
    project_id: int,
    run_id: int,
    job_id: int | None,
    purpose: str,
    effective_config_version: str,
    manifest_digest: str,
    executable_payload: dict[str, Any],
    credential_refs: list[dict[str, Any]],
    created_by: int | None,
) -> ExecutionSnapshot:
    """将完整可执行快照认证加密并独立持久化，加密或密钥不可用时立即失败绝不降级明文。"""
    if purpose not in ALLOWED_EXECUTION_PURPOSES:
        raise AppError(400, "INVALID_SNAPSHOT_PURPOSE", f"不支持的执行快照用途：{purpose}")
    try:
        key_id, ciphertext = encrypt_payload(executable_payload)
    except CryptoKeyError as exc:
        raise AppError(500, "SNAPSHOT_ENCRYPTION_FAILED", f"执行快照加密失败，已中止启动：{exc}") from exc

    snap = ExecutionSnapshot(
        organization_id=org_id,
        project_id=project_id,
        run_id=run_id,
        job_id=job_id,
        schema_version=EXEC_SNAPSHOT_SCHEMA,
        purpose=purpose,
        effective_config_version=effective_config_version,
        manifest_digest=manifest_digest,
        key_id=key_id,
        ciphertext=ciphertext,
        credential_refs_json=list(credential_refs or []),
        created_by=created_by,
    )
    db.add(snap)
    db.flush()
    return snap


def resolve_authorized_snapshot(
    db: Session,
    *,
    snapshot_id: int,
    org_id: int,
    project_id: int,
    run_id: int,
    job_id: int | None,
    expected_purposes: set[str] | frozenset[str] = ALLOWED_EXECUTION_PURPOSES,
    expected_manifest_digest: str = "",
    expected_effective_config_version: str = "",
) -> tuple[ExecutionSnapshot, dict[str, Any]]:
    """仅供授权 Worker 解析并内存解密执行快照，按组织/项目/运行/任务/用途/摘要逐项校验。"""
    snap = db.get(ExecutionSnapshot, snapshot_id)
    if snap is None:
        raise AppError(403, "SNAPSHOT_NOT_FOUND", "加密执行快照不存在，拒绝发起外部请求")
    if snap.organization_id != org_id or snap.project_id != project_id:
        raise AppError(403, "SNAPSHOT_SCOPE_MISMATCH", "执行快照跨组织或跨项目越权访问，已拦截")
    if snap.run_id != run_id:
        raise AppError(403, "SNAPSHOT_RUN_MISMATCH", "执行快照与目标运行记录不匹配，已拦截")
    if job_id is not None and snap.job_id is not None and snap.job_id != job_id:
        raise AppError(403, "SNAPSHOT_JOB_MISMATCH", "执行快照与当前任务不匹配，已拦截")
    if snap.purpose not in expected_purposes:
        raise AppError(403, "SNAPSHOT_PURPOSE_DENIED", "执行快照用途未获当前执行路径授权")
    if snap.revoked_at is not None:
        raise AppError(403, "SNAPSHOT_REVOKED", "执行快照已被吊销，禁止继续执行")
    if expected_manifest_digest and snap.manifest_digest != expected_manifest_digest:
        raise AppError(409, "SNAPSHOT_DIGEST_MISMATCH", "执行快照清单摘要不一致，已阻断")
    if expected_effective_config_version and snap.effective_config_version != expected_effective_config_version:
        raise AppError(409, "SNAPSHOT_CONFIG_MISMATCH", "执行快照有效配置版本不一致，已阻断")

    try:
        payload = decrypt_payload(snap.ciphertext)
    except CryptoKeyError as exc:
        raise AppError(500, "SNAPSHOT_DECRYPTION_FAILED", f"执行快照解密失败（密钥不可用或密文损坏）：{exc}") from exc
    return snap, payload


def rotate_snapshot_key(db: Session, snapshot: ExecutionSnapshot) -> ExecutionSnapshot:
    """使用当前主密钥重加密指定执行快照密文（支持平滑密钥轮换）。"""
    try:
        new_key_id, new_cipher = rotate_ciphertext(snapshot.ciphertext)
    except CryptoKeyError as exc:
        raise AppError(500, "SNAPSHOT_KEY_ROTATION_FAILED", str(exc)) from exc
    snapshot.key_id = new_key_id
    snapshot.ciphertext = new_cipher
    db.flush()
    return snapshot


def revoke_snapshot(db: Session, snapshot: ExecutionSnapshot) -> None:
    """吊销执行快照，阻止任何延迟或重放 Worker 再次解密使用。"""
    if snapshot.revoked_at is None:
        snapshot.revoked_at = datetime.now(UTC)
        db.flush()


def inventory_legacy_manifests(db: Session, *, project_id: int) -> dict[str, Any]:
    """干跑盘点项目中可能遗留的旧版明文/弱脱敏清单，绝不回显任何敏感值且不修改历史数据。"""
    runs = db.scalars(
        select(TestRun).where(TestRun.project_id == project_id, TestRun.run_type == "case_run").order_by(TestRun.id.asc())
    ).all()
    jobs = db.scalars(
        select(Job).where(Job.project_id == project_id, Job.job_type == "case_run").order_by(Job.id.asc())
    ).all()

    legacy_run_ids: list[int] = []
    suspected_run_ids: list[int] = []
    for run in runs:
        summary = run.summary_json if isinstance(run.summary_json, dict) else {}
        manifest = summary.get("execution_manifest")
        if isinstance(manifest, dict) and manifest.get("schema_version") == "manifest-v1":
            legacy_run_ids.append(run.id)
        if _contains_unredacted_secret(summary):
            suspected_run_ids.append(run.id)

    suspected_job_ids: list[int] = []
    for job in jobs:
        payload = job.payload if isinstance(job.payload, dict) else {}
        if _contains_unredacted_secret(payload):
            suspected_job_ids.append(job.id)

    return {
        "dry_run": True,
        "project_id": project_id,
        "requires_owner_approval": True,
        "scanned_runs": len(runs),
        "scanned_jobs": len(jobs),
        "legacy_manifest_v1_run_ids": legacy_run_ids,
        "suspected_unredacted_run_ids": suspected_run_ids,
        "suspected_unredacted_job_ids": suspected_job_ids,
        "cleanup_plan": [
            "1. 如发现 suspected_unredacted_* 非空，立即限制相关报告分享链接并暂停外部分享访问；",
            "2. 对涉及的历史项目凭据与 API Token 制定轮换清单，经负责人审批后执行轮换；",
            "3. 经负责人书面批准后，使用离线清理脚本按受控脱敏视图覆盖历史 summary_json/payload 中的遗留明文字段并保留审计记录。",
        ],
    }


def _contains_unredacted_secret(obj: Any) -> bool:
    candidates = collect_potential_secrets(obj, strict_header_mode=True)
    return any(c and c != MASK_PLACEHOLDER and not c.startswith("<redacted:") for c in candidates)
