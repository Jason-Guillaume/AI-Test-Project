"""SuperAgent 结构化草稿产物审核、乐观锁编辑、Diff 对比、选择性采纳与幂等入库 REST 子路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context, require_project_role
from app.modules.agents.artifact_service import ArtifactService
from app.modules.agents.workspace_schemas import (
    ArtifactCommitRequest,
    ArtifactHumanEditRequest,
    ArtifactRevisionOut,
    ArtifactReworkRequest,
    ArtifactRollbackRequest,
    ArtifactSelectiveApplyRequest,
    ArtifactSuggestionRequest,
    SuperAgentArtifactOut,
)

artifact_router = APIRouter()


@artifact_router.get("/projects/{project_id}/superagent/artifacts", response_model=list[SuperAgentArtifactOut])
def list_artifacts(
    project_id: int,
    task_id: int | None = Query(default=None),
    artifact_type: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[SuperAgentArtifactOut]:
    rows = ArtifactService.list_artifacts(
        db, auth, project_id, task_id=task_id, artifact_type=artifact_type, status=status_filter
    )
    return [SuperAgentArtifactOut.model_validate(a) for a in rows]


@artifact_router.get("/projects/{project_id}/superagent/artifacts/{artifact_id}")
def get_artifact(
    project_id: int,
    artifact_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    detail = ArtifactService.get_artifact(db, auth, project_id, artifact_id)
    return {
        "artifact": SuperAgentArtifactOut.model_validate(detail["artifact"]).model_dump(mode="json"),
        "current_content": detail["current_content"],
        "revisions": [ArtifactRevisionOut.model_validate(r).model_dump(mode="json") for r in detail["revisions"]],
        "suggestions": [ArtifactRevisionOut.model_validate(r).model_dump(mode="json") for r in detail["suggestions"]],
    }


@artifact_router.get(
    "/projects/{project_id}/superagent/artifacts/{artifact_id}/revisions",
    response_model=list[ArtifactRevisionOut],
)
def list_artifact_revisions(
    project_id: int,
    artifact_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[ArtifactRevisionOut]:
    rows = ArtifactService.list_revisions(db, auth, project_id, artifact_id)
    return [ArtifactRevisionOut.model_validate(r) for r in rows]


@artifact_router.get("/projects/{project_id}/superagent/artifacts/{artifact_id}/diff")
def diff_artifact(
    project_id: int,
    artifact_id: int,
    from_rev: int = Query(..., ge=1),
    to_rev: int = Query(..., ge=1),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return ArtifactService.diff_artifact(db, auth, project_id, artifact_id, from_rev=from_rev, to_rev=to_rev)


@artifact_router.put("/projects/{project_id}/superagent/artifacts/{artifact_id}", response_model=SuperAgentArtifactOut)
def save_human_edit(
    project_id: int,
    artifact_id: int,
    body: ArtifactHumanEditRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SuperAgentArtifactOut:
    updated = ArtifactService.save_human_edit(
        db,
        auth,
        project_id,
        artifact_id,
        expected_version=body.expected_version,
        content_json=body.content_json,
        change_note=body.change_note,
    )
    return SuperAgentArtifactOut.model_validate(updated)


@artifact_router.post(
    "/projects/{project_id}/superagent/artifacts/{artifact_id}/suggestions",
    response_model=ArtifactRevisionOut,
    status_code=status.HTTP_201_CREATED,
)
def add_ai_suggestion(
    project_id: int,
    artifact_id: int,
    body: ArtifactSuggestionRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ArtifactRevisionOut:
    require_project_role(db, auth, project_id, min_role="tester")
    rev = ArtifactService.add_ai_suggestion(
        db,
        project_id=project_id,
        artifact_id=artifact_id,
        base_revision=body.base_revision,
        content_json=body.content_json,
        author_type=body.author_type,
        author_label=body.author_label,
    )
    return ArtifactRevisionOut.model_validate(rev)


@artifact_router.post("/projects/{project_id}/superagent/artifacts/{artifact_id}/selective-apply", response_model=SuperAgentArtifactOut)
def selective_apply(
    project_id: int,
    artifact_id: int,
    body: ArtifactSelectiveApplyRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SuperAgentArtifactOut:
    updated = ArtifactService.apply_selective_diff(
        db,
        auth,
        project_id,
        artifact_id,
        source_revision=body.source_revision,
        expected_version=body.expected_version,
        accepted_item_ids=body.accepted_item_ids,
        rejected_item_ids=body.rejected_item_ids,
        accepted_fields=body.accepted_fields,
    )
    return SuperAgentArtifactOut.model_validate(updated)


@artifact_router.post("/projects/{project_id}/superagent/artifacts/{artifact_id}/rollback/{rev}", response_model=SuperAgentArtifactOut)
def rollback_artifact(
    project_id: int,
    artifact_id: int,
    rev: int,
    body: ArtifactRollbackRequest | None = None,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SuperAgentArtifactOut:
    updated = ArtifactService.rollback_artifact(
        db,
        auth,
        project_id,
        artifact_id,
        target_revision=rev,
        expected_version=body.expected_version if body else None,
    )
    return SuperAgentArtifactOut.model_validate(updated)


@artifact_router.post("/projects/{project_id}/superagent/artifacts/{artifact_id}/rework", response_model=SuperAgentArtifactOut)
def request_rework(
    project_id: int,
    artifact_id: int,
    body: ArtifactReworkRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> SuperAgentArtifactOut:
    updated = ArtifactService.request_rework(db, auth, project_id, artifact_id, feedback=body.feedback)
    return SuperAgentArtifactOut.model_validate(updated)


@artifact_router.post("/projects/{project_id}/superagent/artifacts/{artifact_id}/commit")
def commit_artifact(
    project_id: int,
    artifact_id: int,
    body: ArtifactCommitRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return ArtifactService.commit_artifact(
        db,
        auth,
        project_id,
        artifact_id,
        approved_revision=body.approved_revision,
        selected_item_ids=body.selected_item_ids,
        target_expected_versions=body.target_expected_versions,
        extra_options=body.extra_options,
    )
