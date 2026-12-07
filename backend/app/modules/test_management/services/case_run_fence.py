"""用例运行执行前围栏与持久化派发所有权控制模块（D1 / D4）。

核心保障：
1. 在任意出站网络请求前（含业务场景 setup/main/teardown 每一步），在同一数据库边界校验：
   - Worker 租约所有权（claim_token / attempt_no / running / 未取消）；
   - 项目/用例/接口/场景存活状态；
   - 环境完整配置修订（base_url / is_production / headers / variables），严禁非生产静默切生产；
   - 凭据存活与版本指纹（已吊销/跨项目/变更立即阻断）；
2. 持久化写入 ExecutionOperationClaim（claimed -> dispatched -> committed/blocked），
   阻止过期 Worker 启动或提交结果，并防止非幂等请求在崩溃后被重复派发。
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.crypto import compute_keyed_digest
from app.modules.api_testing.models import ApiDefinition
from app.modules.execution.engine_context import ExecutionContext
from app.modules.execution.models import ExecutionOperationClaim, Job
from app.modules.projects.models import Credential, Environment, Project
from app.modules.test_management.models import BusinessScenario, TestCase
from app.modules.test_management.services.execution_manifest import (
    compute_credential_version_fingerprint,
    compute_environment_config_revision,
)


def _check_environment_fence(
    db: Session, project_id: int, exe_env: dict[str, Any]
) -> tuple[bool, str, str]:
    """校验目标环境完整配置未漂移且未从未授权的非生产升级为生产。"""
    env_id = exe_env.get("environment_id")
    if env_id is None:
        return True, "", "env:none"
    live_env = db.scalar(select(Environment).where(Environment.id == int(env_id), Environment.project_id == project_id))
    if live_env is None:
        return False, "执行围栏拦截：目标环境已被删除或无权访问，未发起外部请求", "env:missing"
    observed_rev = compute_environment_config_revision(live_env)
    if live_env.is_production and not bool(exe_env.get("is_production")):
        return False, "执行围栏拦截：目标环境在确认后已变更为生产环境，需重新授权确认，未发起外部请求", observed_rev
    expected_rev = str(exe_env.get("config_revision") or "")
    if not expected_rev or observed_rev != expected_rev:
        return False, "执行围栏拦截：目标环境配置（地址/请求头/变量/生产标记）在确认后发生变更，未发起外部请求", observed_rev
    return True, "", observed_rev


def _check_credentials_fence(
    db: Session, project_id: int, cred_refs: list[dict[str, Any]]
) -> tuple[bool, str, list[str]]:
    """校验所有被引用凭据仍归属当前项目、未被吊销且版本指纹与批准快照一致。"""
    if not cred_refs:
        return True, "", []
    names = [str(ref.get("name") or "") for ref in cred_refs if ref.get("name")]
    live_rows = db.scalars(
        select(Credential).where(Credential.project_id == project_id, Credential.name.in_(names))
    ).all()
    by_name = {c.name: c for c in live_rows}
    observed_fps: list[str] = []
    for ref in cred_refs:
        name = str(ref.get("name") or "")
        expected_id = ref.get("credential_id")
        expected_fp = str(ref.get("version_fingerprint") or "")
        live = by_name.get(name)
        if live is None or (expected_id is not None and live.id != int(expected_id)):
            return False, f"执行围栏拦截：项目凭据「{name}」已吊销、删除或跨项目越权，未发起外部请求", observed_fps
        obs_fp = compute_credential_version_fingerprint(live)
        observed_fps.append(f"{name}:{obs_fp}")
        if expected_fp and obs_fp != expected_fp:
            return False, f"执行围栏拦截：项目凭据「{name}」在确认后发生变更，需重新预览确认，未发起外部请求", observed_fps
    return True, "", observed_fps


def _check_assets_fence(
    db: Session, project_id: int, group: list[dict[str, Any]], *, extra_api_ids: set[int] | None = None
) -> tuple[bool, str, dict[str, Any]]:
    """校验关联用例、接口、场景及场景内嵌接口仍处于活跃未删除状态。"""
    case_ids = [int(t["case_id"]) for t in group]
    live_cases = {
        c.id: c
        for c in db.scalars(
            select(TestCase).where(
                TestCase.project_id == project_id,
                TestCase.id.in_(case_ids),
                TestCase.deleted_at.is_(None),
                TestCase.archived_at.is_(None),
            )
        ).all()
    }
    if len(live_cases) != len(set(case_ids)):
        return False, "执行围栏拦截：关联用例在排队期间已被归档或删除，未发起外部请求", {}

    first = group[0]
    observed_cases = {cid: c.version for cid, c in live_cases.items()}
    if first["asset_type"] == "api_definition":
        live_api = db.scalar(
            select(ApiDefinition).where(
                ApiDefinition.id == int(first["asset_id"]),
                ApiDefinition.project_id == project_id,
                ApiDefinition.deleted_at.is_(None),
            )
        )
        if live_api is None:
            return False, "执行围栏拦截：关联接口已被删除，未发起外部请求", {}
        return True, "", {"observed_asset_revision": str(live_api.version), "observed_case_versions": observed_cases}

    if first["asset_type"] == "scenario":
        live_sc = db.scalar(
            select(BusinessScenario).where(
                BusinessScenario.id == int(first["asset_id"]),
                BusinessScenario.project_id == project_id,
                BusinessScenario.deleted_at.is_(None),
            )
        )
        if live_sc is None:
            return False, "执行围栏拦截：关联业务场景已被删除，未发起外部请求", {}
        snap = first.get("asset_snapshot") if isinstance(first.get("asset_snapshot"), dict) else {}
        step_api_ids = {int(k) for k in (snap.get("step_api_snapshots") or {}) if str(k).isdigit()}
        if extra_api_ids:
            step_api_ids |= set(extra_api_ids)
        if step_api_ids:
            active_apis = set(
                db.scalars(
                    select(ApiDefinition.id).where(
                        ApiDefinition.project_id == project_id,
                        ApiDefinition.id.in_(list(step_api_ids)),
                        ApiDefinition.deleted_at.is_(None),
                    )
                ).all()
            )
            missing_apis = sorted(step_api_ids - active_apis)
            if missing_apis:
                return False, f"执行围栏拦截：场景步骤引用的接口 {missing_apis[:5]} 已被删除，未发起外部请求", {}
        return True, "", {"observed_asset_revision": str(live_sc.version), "observed_case_versions": observed_cases}

    return True, "", {"observed_case_versions": observed_cases}


def verify_runtime_fence(
    db: Session,
    *,
    ctx: ExecutionContext,
    project_id: int,
    group: list[dict[str, Any]],
    exe_env: dict[str, Any],
    cred_refs: list[dict[str, Any]],
    intended_config_version: str,
    extra_api_ids: set[int] | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """统一执行前围栏：所有权 + 项目 + 环境完整配置 + 凭据版本 + 资产存活，返回 intended/observed 版本。"""
    base_obs: dict[str, Any] = {"intended_config_version": intended_config_version, "observed_config_version": ""}
    if not ctx.verify_ownership(db):
        return False, "执行围栏拦截：当前 Worker 租约已失效或任务已被接管/取消，未发起外部请求", base_obs

    proj = db.scalar(
        select(Project).where(Project.id == project_id, Project.deleted_at.is_(None), Project.archived_at.is_(None))
    )
    if proj is None:
        return False, "执行围栏拦截：所属项目已归档或删除，未发起外部请求", base_obs

    ok_env, err_env, obs_env_rev = _check_environment_fence(db, project_id, exe_env)
    ok_cred, err_cred, obs_cred_fps = _check_credentials_fence(db, project_id, cred_refs)
    ok_asset, err_asset, asset_obs = _check_assets_fence(db, project_id, group, extra_api_ids=extra_api_ids)
    observed_ver = compute_keyed_digest(
        {
            "project_id": project_id,
            "env_rev": obs_env_rev,
            "cred_fps": obs_cred_fps,
            "asset_obs": asset_obs,
        },
        purpose="observed_config_version",
    )[:32]
    obs_meta = {**base_obs, **asset_obs, "observed_env_revision": obs_env_rev, "observed_config_version": observed_ver}
    if not ok_env:
        return False, err_env, obs_meta
    if not ok_cred:
        return False, err_cred, obs_meta
    if not ok_asset:
        return False, err_asset, obs_meta
    return True, "", obs_meta


def claim_and_mark_dispatched(
    db: Session,
    *,
    project_id: int,
    run_id: int,
    ctx: ExecutionContext,
    operation_key: str,
    is_idempotent: bool,
    intended_config_version: str,
    observed_config_version: str,
) -> tuple[bool, str]:
    """在发起外部网络 I/O 前原子校验 Worker 所有权并持久化 dispatched 状态，杜绝过期 Worker 与非幂等重放。"""
    job = db.scalar(select(Job).where(Job.id == ctx.job_id).with_for_update())
    if job is None or job.status != "running" or job.cancel_requested:
        return False, "执行围栏拦截：任务已结束或被取消，未发起外部请求"
    if ctx.claim_token and job.claim_token != ctx.claim_token:
        return False, "执行围栏拦截：Worker 所有权令牌已过期，已拦截延迟派发"
    if ctx.attempt_no and job.attempt_no != ctx.attempt_no:
        return False, "执行围栏拦截：Worker 尝试序号已过期，已拦截延迟派发"

    now = datetime.now(UTC)
    existing = db.scalar(
        select(ExecutionOperationClaim)
        .where(ExecutionOperationClaim.run_id == run_id, ExecutionOperationClaim.operation_key == operation_key)
        .with_for_update()
    )
    if existing is not None:
        if existing.state in {"dispatched", "committed", "ambiguous_unknown"} and not is_idempotent:
            return False, "执行围栏拦截：该非幂等操作已派发或存在待对账状态，禁止重复执行"
        existing.job_id = ctx.job_id
        existing.claim_token = ctx.claim_token
        existing.attempt_no = ctx.attempt_no
        existing.state = "dispatched"
        existing.intended_config_version = intended_config_version
        existing.observed_config_version = observed_config_version
        existing.dispatched_at = now
        db.commit()
        return True, ""

    try:
        with db.begin_nested():
            db.add(
                ExecutionOperationClaim(
                    project_id=project_id,
                    run_id=run_id,
                    job_id=ctx.job_id,
                    operation_key=operation_key,
                    claim_token=ctx.claim_token,
                    attempt_no=ctx.attempt_no,
                    state="dispatched",
                    is_idempotent=is_idempotent,
                    intended_config_version=intended_config_version,
                    observed_config_version=observed_config_version,
                    claimed_at=now,
                    dispatched_at=now,
                )
            )
            db.flush()
    except IntegrityError:
        return False, "执行围栏拦截：并发派发同一操作标识冲突，已阻断重复请求"
    db.commit()
    return True, ""


def mark_claim_terminal(
    db: Session,
    *,
    run_id: int,
    ctx: ExecutionContext,
    operation_key: str,
    state: str,
    block_reason: str = "",
) -> bool:
    """提交结果前复检 Worker 所有权并落库操作终态；若所有权已失效则拒绝提交返回 False。"""
    job = db.scalar(select(Job).where(Job.id == ctx.job_id).with_for_update())
    if job is None or job.status != "running":
        return False
    if ctx.claim_token and job.claim_token != ctx.claim_token:
        return False
    if ctx.attempt_no and job.attempt_no != ctx.attempt_no:
        return False

    claim = db.scalar(
        select(ExecutionOperationClaim)
        .where(ExecutionOperationClaim.run_id == run_id, ExecutionOperationClaim.operation_key == operation_key)
        .with_for_update()
    )
    if claim is not None:
        if claim.claim_token and ctx.claim_token and claim.claim_token != ctx.claim_token:
            return False
        claim.state = state
        claim.block_reason = block_reason[:1000]
        claim.committed_at = datetime.now(UTC)
    return True
