"""跨修订条目身份、语义检查和脚本文件意图补偿。"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.core.errors import AppError
from app.modules.agents.artifact_committers import commit_artifact_item
from app.modules.agents.closure_models import SuperAgentArtifactItemCommit
from app.modules.agents.file_intent_manager import mark_file_intent_status, stage_script_write_intent
from app.modules.agents.workspace_models import SuperAgentArtifact
from app.modules.automation.local_project_service import LocalProjectService
from app.modules.automation.script_fs import validate_authorized_path, validate_subpath_within_workspace


def content_hash(item: dict[str, Any]) -> str:
    payload = json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode()).hexdigest()


def commit_identity_action(
    committed_map: dict[str, Any], artifact_id: int, item_id: str, item: dict[str, Any], explicit_ids: set[str],
) -> dict[str, Any]:
    """同一条目跨修订复用原资源。内容变化必须显式更新，不能另建一份。"""
    stable, prior = _prior_commit(committed_map, artifact_id, item_id)
    hashed = content_hash(item)
    explicit = item_id in explicit_ids or bool(item.get("explicit_update"))
    if prior is None:
        return {"action": "create", "stable": stable, "item": item, "content_hash": hashed}
    if not explicit:
        if prior.get("content_hash") in (None, hashed):
            return {"action": "reuse", "stable": stable, "prior": prior, "content_hash": hashed}
        return {"action": "locked", "stable": stable, "prior": prior, "message": "已入库条目已变化，需要显式更新原资源"}
    expected = item.get("expected_resource_version")
    if expected is not None and prior.get("version") not in (None, expected):
        return {"action": "conflict", "prior": prior, "message": "目标资源版本已变化"}
    return {"action": "update", "stable": stable, "prior": prior, "item": _with_target(item, prior), "content_hash": hashed}


def _stage_script_intent_if_needed(
    db: Session,
    auth: AuthContext,
    project_id: int,
    artifact: SuperAgentArtifact,
    item_id: str,
    payload: dict[str, Any],
    extra: dict[str, Any],
) -> int | None:
    if artifact.artifact_type != "script":
        return None
    rel_path = str(payload.get("rel_path") or payload.get("path") or "tests/test_superagent_generated.py")
    code = str(payload.get("code") or payload.get("content") or "")
    lp_id = payload.get("local_project_id") or extra.get("local_project_id")
    lps = LocalProjectService.list_local_projects(db, auth, project_id)
    if lp_id is None:
        if len(lps) != 1:
            return None
        lp = lps[0]
    else:
        lp = next((row for row in lps if row.id == int(lp_id)), None)
        if lp is None:
            return None
    root = validate_authorized_path(lp.root_path, must_exist=True)
    target_path = validate_subpath_within_workspace(root, rel_path)
    return stage_script_write_intent(
        project_id=project_id,
        artifact_id=artifact.id,
        revision_no=artifact.current_revision,
        item_id=item_id,
        target_path=target_path,
        new_content=code,
    )


def _upsert_durable_item_commit(
    db: Session,
    *,
    project_id: int,
    artifact: SuperAgentArtifact,
    item_id: str,
    ref: dict[str, Any],
    hashed: str,
    user_id: int,
) -> None:
    res_id = int(ref.get("id") or ref.get("local_project_id") or 0)
    res_ver = int(ref.get("version") or ref.get("revision_no") or 1)
    row = db.scalar(
        select(SuperAgentArtifactItemCommit).where(
            SuperAgentArtifactItemCommit.artifact_id == artifact.id,
            SuperAgentArtifactItemCommit.item_id == item_id,
        )
    )
    if row is None:
        db.add(
            SuperAgentArtifactItemCommit(
                project_id=project_id,
                artifact_id=artifact.id,
                item_id=item_id,
                resource_type=str(ref.get("resource_type") or artifact.artifact_type),
                resource_id=res_id,
                resource_version=res_ver,
                content_hash=hashed,
                committed_revision_no=artifact.current_revision,
                committed_by=user_id,
            )
        )
    else:
        row.resource_id = res_id
        row.resource_version = res_ver
        row.content_hash = hashed
        row.committed_revision_no = artifact.current_revision
        row.committed_by = user_id


def apply_one_commit(
    db: Session, auth: AuthContext, project_id: int, org_id: int, artifact: SuperAgentArtifact, item_id: str,
    item: dict[str, Any], index: int, committed_map: dict[str, Any], revision_prefix: str,
    target_versions: dict[str, Any], extra: dict[str, Any], explicit_ids: set[str],
    staged_intent_ids: list[int] | None = None,
) -> dict[str, Any]:
    """按稳定身份复用、拒绝或更新一条草稿，持久化条目映射并登记脚本两阶段意向。"""
    decision = commit_identity_action(committed_map, artifact.id, item_id, item, explicit_ids)
    if decision["action"] == "reuse":
        committed_map[revision_prefix + item_id] = decision["prior"]
        committed_map[decision["stable"]] = decision["prior"]
        return {"item_id": item_id, "idempotent_reused": True, **decision["prior"]}
    if decision["action"] == "locked":
        raise AppError(409, "ARTIFACT_ITEM_LOCKED", decision["message"])
    if decision["action"] == "conflict":
        raise AppError(409, "TARGET_RESOURCE_CONFLICT", decision["message"])
    payload = decision["item"]
    intent_id = _stage_script_intent_if_needed(db, auth, project_id, artifact, item_id, payload, extra)
    if intent_id is not None and staged_intent_ids is not None:
        staged_intent_ids.append(intent_id)
    ref = commit_artifact_item(
        db, auth, project_id, org_id, artifact_id=artifact.id, artifact_type=artifact.artifact_type, item=payload,
        idx=index, target_expected_versions=target_versions, extra_options=extra,
    )
    if intent_id is not None:
        mark_file_intent_status(intent_id, "written")
        ref["file_intent_id"] = intent_id
    ref["content_hash"] = decision["content_hash"]
    ref["trace"] = {"task_id": artifact.task_id, "artifact_id": artifact.id, "worker_run_id": artifact.worker_run_id}
    _upsert_durable_item_commit(
        db, project_id=project_id, artifact=artifact, item_id=item_id, ref=ref, hashed=decision["content_hash"], user_id=auth.user_id
    )
    committed_map[decision["stable"]] = ref
    committed_map[revision_prefix + item_id] = ref
    return {"item_id": item_id, "idempotent_reused": False, **ref}


def stage_file_intent(artifact: SuperAgentArtifact, item_id: str, rel_path: str, hashed: str) -> None:
    """把文件写入意图记在当前事务的产物上，避免第二条连接等待同一行。"""
    report = dict(artifact.review_report_json or {})
    intents = dict(report.get("file_intents") or {})
    intents[item_id] = {"rel_path": rel_path, "content_hash": hashed, "state": "writing"}
    report["file_intents"] = intents
    artifact.review_report_json = report


def file_intent(db: Session, artifact: SuperAgentArtifact, item_id: str) -> dict[str, Any] | None:
    report = artifact.review_report_json or {}
    intent = dict(report.get("file_intents") or {}).get(item_id)
    if not isinstance(intent, dict):
        db.expire(artifact, ["review_report_json"])
        report = artifact.review_report_json or {}
        intent = dict(report.get("file_intents") or {}).get(item_id)
    return intent if isinstance(intent, dict) else None


def semantic_findings(artifact_type: str, items: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """返回会阻断提交的错误，以及不能把草稿说成已通过测试的警告。"""
    errors: list[str] = []
    warnings: list[str] = []
    for index, item in enumerate(items, start=1):
        errors.extend(_item_errors(artifact_type, item, index))
    if artifact_type == "script":
        warnings.append("脚本尚未执行，静态检查通过也不能标记为测试通过")
    return errors, warnings


def _prior_commit(committed_map: dict[str, Any], artifact_id: int, item_id: str) -> tuple[str, dict[str, Any] | None]:
    stable = f"artifact:{artifact_id}:item:{item_id}"
    if isinstance(committed_map.get(stable), dict):
        return stable, committed_map[stable]
    suffix = f":item:{item_id}"
    for key, ref in committed_map.items():
        if str(key).endswith(suffix) and isinstance(ref, dict):
            return stable, ref
    return stable, None


def _with_target(item: dict[str, Any], prior: dict[str, Any]) -> dict[str, Any]:
    updated = dict(item)
    resource = prior.get("resource_type")
    prior_id = prior.get("id")
    if prior_id:
        updated.setdefault("target_id", prior_id)
        if prior.get("version") is not None:
            updated.setdefault("expected_version", prior.get("version"))
        if resource in {"test_case", "web_step"}:
            updated.setdefault("target_case_id", prior_id)
        elif resource in {"api_definition", "api_request"}:
            updated.setdefault("target_api_id", prior_id)
            updated.setdefault("api_definition_id", prior_id)
    elif resource == "script" and prior.get("sha256"):
        updated.setdefault("expected_sha256", prior["sha256"])
    return updated


def _item_errors(artifact_type: str, item: dict[str, Any], index: int) -> list[str]:
    if artifact_type == "scenario_flow" and not item.get("steps"):
        return [f"第 {index} 条场景缺少步骤"]
    if artifact_type == "web_step" and not (item.get("locator") or item.get("steps") or item.get("assertions")):
        return [f"第 {index} 条 Web 步骤缺少定位器、步骤或断言"]
    if artifact_type == "mock_rule" and not (item.get("path_pattern") or item.get("path")):
        return [f"第 {index} 条 Mock 规则缺少匹配路径"]
    if artifact_type == "data_template" and not item.get("name"):
        return [f"第 {index} 条数据模板缺少名称"]
    if artifact_type == "report" and not item.get("run_id"):
        return [f"第 {index} 条报告缺少真实运行记录"]
    return []
