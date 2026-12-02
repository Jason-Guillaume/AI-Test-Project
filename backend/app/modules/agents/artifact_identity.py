"""跨修订条目身份、语义检查和脚本文件意图补偿。"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy.orm import Session

from app.core.deps import AuthContext
from app.core.errors import AppError
from app.modules.agents.artifact_committers import commit_artifact_item
from app.modules.agents.workspace_models import SuperAgentArtifact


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


def apply_one_commit(
    db: Session, auth: AuthContext, project_id: int, org_id: int, artifact: SuperAgentArtifact, item_id: str,
    item: dict[str, Any], index: int, committed_map: dict[str, Any], revision_prefix: str,
    target_versions: dict[str, Any], extra: dict[str, Any], explicit_ids: set[str],
) -> dict[str, Any]:
    """按稳定身份复用、拒绝或更新一条草稿。"""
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
    if artifact.artifact_type == "script":
        stage_file_intent(artifact, item_id, str(payload.get("rel_path") or payload.get("path") or ""), decision["content_hash"])
    ref = commit_artifact_item(
        db, auth, project_id, org_id, artifact_id=artifact.id, artifact_type=artifact.artifact_type, item=payload,
        idx=index, target_expected_versions=target_versions, extra_options=extra,
    )
    ref["content_hash"] = decision["content_hash"]
    ref["trace"] = {"task_id": artifact.task_id, "artifact_id": artifact.id, "worker_run_id": artifact.worker_run_id}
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
    if resource == "test_case" and prior.get("id"):
        updated.setdefault("target_case_id", prior["id"])
        updated.setdefault("expected_version", prior.get("version"))
    if resource in {"api_definition", "api_request"} and prior.get("id"):
        updated.setdefault("target_api_id", prior["id"])
        updated.setdefault("expected_version", prior.get("version"))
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
