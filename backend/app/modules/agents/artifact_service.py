"""SuperAgent 结构化草稿产物全生命周期服务（乐观锁、人机协同 Diff、选择性采纳、回滚与幂等入库）。

安全与一致性不变量：
- 人工保存严格校验 expected_version，冲突返回 409 ARTIFACT_VERSION_CONFLICT；
- AI 后续建议仅以 is_suggestion=True 独立修订落库，绝不覆盖人工新修订；
- 正式入库强制绑定 approved_revision 与 target_expected_versions，逐项幂等键去重并委托真实业务 Service。
"""
from __future__ import annotations

import copy
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.agents.artifact_identity import apply_one_commit
from app.modules.agents.artifacts.diff import (
    compute_structured_diff,
    extract_items_list,
    item_identity,
    merge_selective_content,
)
from app.modules.agents.event_store import emit_event
from app.modules.agents.file_intent_manager import compensate_file_intents, mark_file_intent_status
from app.modules.agents.workspace_models import (
    SuperAgentArtifact,
    SuperAgentArtifactRevision,
    SuperAgentHumanRequest,
)
from app.modules.system.service import record_audit


def _max_revision_no(db: Session, artifact_id: int) -> int:
    val = db.scalar(
        select(func.max(SuperAgentArtifactRevision.revision_no)).where(
            SuperAgentArtifactRevision.artifact_id == artifact_id
        )
    )
    return int(val or 0)


def _get_revision_row(db: Session, artifact_id: int, revision_no: int) -> SuperAgentArtifactRevision:
    row = db.scalar(
        select(SuperAgentArtifactRevision).where(
            SuperAgentArtifactRevision.artifact_id == artifact_id,
            SuperAgentArtifactRevision.revision_no == revision_no,
        )
    )
    if row is None:
        raise AppError(404, "ARTIFACT_REVISION_NOT_FOUND", f"未找到产物修订版本 r{revision_no}")
    return row


class ArtifactService:
    """SuperAgent 结构化产物修订、冲突保护、选择性采纳与幂等入库服务。"""

    @staticmethod
    def create_artifact_draft(
        db: Session,
        *,
        project_id: int,
        task_id: int,
        worker_run_id: int | None,
        artifact_type: str,
        title: str,
        content_json: dict[str, Any],
        source_refs: list[dict[str, Any]] | None = None,
        author_type: str = "worker",
        author_label: str = "",
        idempotency_key: str | None = None,
    ) -> SuperAgentArtifact:
        """持久化结构化草稿产物及初始修订 r1（支持幂等键防重复创建）。"""
        if idempotency_key:
            existing = db.scalar(select(SuperAgentArtifact).where(SuperAgentArtifact.idempotency_key == idempotency_key))
            if existing is not None:
                return existing
        art = SuperAgentArtifact(
            project_id=project_id, task_id=task_id, worker_run_id=worker_run_id,
            artifact_type=artifact_type, title=title[:240], status="draft",
            current_revision=1, review_status="pending", source_refs_json=list(source_refs or []),
            idempotency_key=idempotency_key, version=1, created_by_worker=author_label[:120],
        )
        db.add(art)
        db.flush()
        db.add(
            SuperAgentArtifactRevision(
                artifact_id=art.id, project_id=project_id, revision_no=1,
                author_type=author_type, author_label=author_label[:120], base_revision=0,
                content_json=content_json, diff_summary_json={"summary": "初始草稿生成"}, is_suggestion=False,
            )
        )
        db.flush()
        emit_event(
            db, project_id=project_id, task_id=task_id, worker_run_id=worker_run_id,
            event_family="artifact.created",
            payload={"artifact_id": art.id, "artifact_type": art.artifact_type, "title": art.title, "revision_no": 1, "review_status": "pending"},
        )
        return art

    @staticmethod
    def list_artifacts(
        db: Session, auth: AuthContext, project_id: int, *, task_id: int | None = None, artifact_type: str | None = None, status: str | None = None
    ) -> list[SuperAgentArtifact]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(SuperAgentArtifact).where(SuperAgentArtifact.project_id == project_id)
        if task_id is not None:
            stmt = stmt.where(SuperAgentArtifact.task_id == task_id)
        if artifact_type:
            stmt = stmt.where(SuperAgentArtifact.artifact_type == artifact_type)
        if status:
            stmt = stmt.where(SuperAgentArtifact.status == status)
        return list(db.scalars(stmt.order_by(SuperAgentArtifact.id.desc()).limit(200)).all())

    @staticmethod
    def get_artifact(db: Session, auth: AuthContext, project_id: int, artifact_id: int) -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="viewer")
        art = db.scalar(select(SuperAgentArtifact).where(SuperAgentArtifact.id == artifact_id, SuperAgentArtifact.project_id == project_id))
        if art is None:
            raise AppError(404, "ARTIFACT_NOT_FOUND", "草稿产物不存在")
        cur_rev = _get_revision_row(db, art.id, art.current_revision)
        revs = list(
            db.scalars(
                select(SuperAgentArtifactRevision)
                .where(SuperAgentArtifactRevision.artifact_id == art.id)
                .order_by(SuperAgentArtifactRevision.revision_no.desc())
            ).all()
        )
        return {"artifact": art, "current_content": cur_rev.content_json, "revisions": revs, "suggestions": [r for r in revs if r.is_suggestion]}

    @staticmethod
    def list_revisions(db: Session, auth: AuthContext, project_id: int, artifact_id: int) -> list[SuperAgentArtifactRevision]:
        require_project_role(db, auth, project_id, min_role="viewer")
        if db.scalar(select(SuperAgentArtifact.id).where(SuperAgentArtifact.id == artifact_id, SuperAgentArtifact.project_id == project_id)) is None:
            raise AppError(404, "ARTIFACT_NOT_FOUND", "草稿产物不存在")
        return list(
            db.scalars(
                select(SuperAgentArtifactRevision)
                .where(SuperAgentArtifactRevision.artifact_id == artifact_id)
                .order_by(SuperAgentArtifactRevision.revision_no.desc())
            ).all()
        )

    @staticmethod
    def diff_artifact(
        db: Session, auth: AuthContext, project_id: int, artifact_id: int, *, from_rev: int, to_rev: int
    ) -> dict[str, Any]:
        require_project_role(db, auth, project_id, min_role="viewer")
        art = db.scalar(select(SuperAgentArtifact).where(SuperAgentArtifact.id == artifact_id, SuperAgentArtifact.project_id == project_id))
        if art is None:
            raise AppError(404, "ARTIFACT_NOT_FOUND", "草稿产物不存在")
        rev_a = _get_revision_row(db, art.id, from_rev)
        rev_b = _get_revision_row(db, art.id, to_rev)
        return {"artifact_id": art.id, "from_rev": from_rev, "to_rev": to_rev, **compute_structured_diff(rev_a.content_json or {}, rev_b.content_json or {})}

    @staticmethod
    def save_human_edit(
        db: Session, auth: AuthContext, project_id: int, artifact_id: int, *, expected_version: int, content_json: dict[str, Any], change_note: str = ""
    ) -> SuperAgentArtifact:
        """人工编辑保存：严格乐观锁校验 expected_version，冲突返回 409 ARTIFACT_VERSION_CONFLICT。"""
        require_project_role(db, auth, project_id, min_role="tester")
        art = db.scalar(
            select(SuperAgentArtifact)
            .where(SuperAgentArtifact.id == artifact_id, SuperAgentArtifact.project_id == project_id)
            .with_for_update(key_share=True)
        )
        if art is None:
            raise AppError(404, "ARTIFACT_NOT_FOUND", "草稿产物不存在")
        if art.version != expected_version:
            raise AppError(409, "ARTIFACT_VERSION_CONFLICT", f"产物版本冲突：期望版本 v{expected_version}，当前最新版本为 v{art.version}，请先对比差异后再保存")
        prev_rev = _get_revision_row(db, art.id, art.current_revision)
        new_rev_no = _max_revision_no(db, art.id) + 1
        diff_summary = compute_structured_diff(prev_rev.content_json or {}, content_json)
        db.add(
            SuperAgentArtifactRevision(
                artifact_id=art.id, project_id=project_id, revision_no=new_rev_no,
                author_type="human", author_label=auth.username, author_user_id=auth.user_id,
                base_revision=art.current_revision, content_json=content_json,
                diff_summary_json={"note": change_note or "人工编辑保存", "changed_field_count": diff_summary["changed_field_count"]},
                is_suggestion=False,
            )
        )
        art.current_revision = new_rev_no
        art.version += 1
        art.review_status = "pending"
        art.review_report_json = {}
        db.execute(update(SuperAgentHumanRequest).where(
            SuperAgentHumanRequest.artifact_id == art.id,
            SuperAgentHumanRequest.request_type == "artifact_review",
            SuperAgentHumanRequest.status == "pending",
        ).values(status="superseded"))
        emit_event(
            db, project_id=project_id, task_id=art.task_id, worker_run_id=art.worker_run_id,
            event_family="artifact.updated",
            payload={"artifact_id": art.id, "artifact_type": art.artifact_type, "revision_no": new_rev_no, "version": art.version, "author_type": "human", "is_suggestion": False},
        )
        db.commit()
        db.refresh(art)
        return art

    @staticmethod
    def add_ai_suggestion(
        db: Session, *, project_id: int, artifact_id: int, base_revision: int, content_json: dict[str, Any], author_type: str = "worker", author_label: str = "AI Worker"
    ) -> SuperAgentArtifactRevision:
        """人工已编辑或并发返修时，AI 建议仅作为独立 is_suggestion=True 修订存储，绝不覆盖人工新修订。"""
        art = db.scalar(
            select(SuperAgentArtifact)
            .where(SuperAgentArtifact.id == artifact_id, SuperAgentArtifact.project_id == project_id)
            .with_for_update(key_share=True)
        )
        if art is None:
            raise AppError(404, "ARTIFACT_NOT_FOUND", "草稿产物不存在")
        cur_rev = _get_revision_row(db, art.id, art.current_revision)
        new_rev_no = _max_revision_no(db, art.id) + 1
        diff_summary = compute_structured_diff(cur_rev.content_json or {}, content_json)
        rev = SuperAgentArtifactRevision(
            artifact_id=art.id, project_id=project_id, revision_no=new_rev_no,
            author_type=author_type, author_label=author_label[:120], base_revision=base_revision,
            content_json=content_json,
            diff_summary_json={"note": "AI 独立修订建议（未覆盖人工版本）", "changed_field_count": diff_summary["changed_field_count"]},
            is_suggestion=True,
        )
        db.add(rev)
        db.flush()
        emit_event(
            db, project_id=project_id, task_id=art.task_id, worker_run_id=art.worker_run_id,
            event_family="artifact.updated",
            payload={"artifact_id": art.id, "artifact_type": art.artifact_type, "revision_no": new_rev_no, "base_revision": base_revision, "current_revision": art.current_revision, "is_suggestion": True},
        )
        db.commit()
        db.refresh(rev)
        return rev

    @staticmethod
    def apply_selective_diff(
        db: Session, auth: AuthContext, project_id: int, artifact_id: int, *,
        source_revision: int, expected_version: int,
        accepted_item_ids: list[str] | None = None, rejected_item_ids: list[str] | None = None, accepted_fields: list[str] | None = None,
    ) -> SuperAgentArtifact:
        require_project_role(db, auth, project_id, min_role="tester")
        art = db.scalar(select(SuperAgentArtifact).where(SuperAgentArtifact.id == artifact_id, SuperAgentArtifact.project_id == project_id))
        if art is None:
            raise AppError(404, "ARTIFACT_NOT_FOUND", "草稿产物不存在")
        cur_content = _get_revision_row(db, art.id, art.current_revision).content_json or {}
        src_content = _get_revision_row(db, art.id, source_revision).content_json or {}
        merged = merge_selective_content(
            cur_content, src_content,
            accepted_item_ids=accepted_item_ids, rejected_item_ids=rejected_item_ids, accepted_fields=accepted_fields,
        )
        return ArtifactService.save_human_edit(
            db, auth, project_id, artifact_id,
            expected_version=expected_version, content_json=merged, change_note=f"选择性采纳修订 r{source_revision}",
        )

    @staticmethod
    def rollback_artifact(
        db: Session, auth: AuthContext, project_id: int, artifact_id: int, *, target_revision: int, expected_version: int | None = None
    ) -> SuperAgentArtifact:
        require_project_role(db, auth, project_id, min_role="tester")
        art = db.scalar(select(SuperAgentArtifact).where(SuperAgentArtifact.id == artifact_id, SuperAgentArtifact.project_id == project_id))
        if art is None:
            raise AppError(404, "ARTIFACT_NOT_FOUND", "草稿产物不存在")
        target = _get_revision_row(db, art.id, target_revision)
        exp = expected_version if expected_version is not None else art.version
        return ArtifactService.save_human_edit(
            db, auth, project_id, artifact_id,
            expected_version=exp, content_json=copy.deepcopy(target.content_json or {}), change_note=f"回滚至修订 r{target_revision}",
        )

    @staticmethod
    def request_rework(db: Session, auth: AuthContext, project_id: int, artifact_id: int, *, feedback: str) -> SuperAgentArtifact:
        require_project_role(db, auth, project_id, min_role="tester")
        art = db.scalar(select(SuperAgentArtifact).where(SuperAgentArtifact.id == artifact_id, SuperAgentArtifact.project_id == project_id))
        if art is None:
            raise AppError(404, "ARTIFACT_NOT_FOUND", "草稿产物不存在")
        art.review_status = "needs_rework"
        report = dict(art.review_report_json or {})
        history = list(report.get("human_feedback") or [])
        history.append({"user": auth.username, "feedback": feedback, "at": datetime.now(UTC).isoformat()})
        report["human_feedback"] = history
        art.review_report_json = report
        emit_event(
            db, project_id=project_id, task_id=art.task_id, worker_run_id=art.worker_run_id,
            event_family="artifact.reviewed",
            payload={"artifact_id": art.id, "artifact_type": art.artifact_type, "revision_no": art.current_revision, "review_status": "needs_rework", "feedback": feedback},
        )
        db.commit()
        db.refresh(art)
        return art

    @staticmethod
    def _finalize_commit_records(
        db: Session, auth: AuthContext, org_id: int, project_id: int, art: SuperAgentArtifact,
        approved_revision: int, indexed: dict[str, Any], selected: set[str],
        committed_map: dict[str, Any], revision_prefix: str, results: list[dict[str, Any]],
    ) -> None:
        art.committed_refs_json = committed_map
        art.status = (
            "committed"
            if all(f"artifact:{art.id}:item:{iid}" in committed_map or revision_prefix + iid in committed_map for iid in indexed)
            else "partially_committed"
        )
        for req in db.scalars(
            select(SuperAgentHumanRequest).where(
                SuperAgentHumanRequest.artifact_id == art.id, SuperAgentHumanRequest.request_type == "artifact_review",
                SuperAgentHumanRequest.status == "pending", SuperAgentHumanRequest.bound_revision == approved_revision,
            )
        ).all():
            req.status, req.decided_by, req.decided_at = "approved", auth.user_id, datetime.now(UTC)
            req.response_json = {"approved_revision": approved_revision, "selected_item_ids": sorted(selected), "committed_count": len(results)}
        record_audit(
            db, action="superagent.artifact.commit", resource_type="superagent_artifact", resource_id=art.id,
            summary=f"审核入库产物 #{art.id} ({art.artifact_type}, r{approved_revision}, 共 {len(results)} 项)",
            actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        emit_event(
            db, project_id=project_id, task_id=art.task_id, worker_run_id=art.worker_run_id, event_family="artifact.committed",
            payload={"artifact_id": art.id, "artifact_type": art.artifact_type, "revision_no": approved_revision, "committed_refs": results},
        )

    @staticmethod
    def commit_artifact(
        db: Session, auth: AuthContext, project_id: int, artifact_id: int, *,
        approved_revision: int, selected_item_ids: list[str] | None = None,
        target_expected_versions: dict[str, Any] | None = None, extra_options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """版本绑定 + 逐项幂等键去重 + 委托真实业务 Service 正式入库。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        art = db.scalar(
            select(SuperAgentArtifact).where(SuperAgentArtifact.id == artifact_id, SuperAgentArtifact.project_id == project_id).with_for_update(key_share=True)
        )
        if art is None:
            raise AppError(404, "ARTIFACT_NOT_FOUND", "草稿产物不存在")
        if approved_revision != art.current_revision:
            raise AppError(409, "ARTIFACT_REVISION_STALE", f"批准修订号已过期：提交批准 r{approved_revision}，当前最新修订为 r{art.current_revision}，请复核最新版")

        content = _get_revision_row(db, art.id, approved_revision).content_json or {}
        _, raw_items = extract_items_list(content)
        indexed = {item_identity(item, idx): item for idx, item in enumerate(raw_items)}
        if len(indexed) != len(raw_items):
            raise AppError(422, "ARTIFACT_ITEM_DUPLICATE", "草稿中存在重复条目 ID")
        selected = set(selected_item_ids) if selected_item_ids is not None else set(indexed)
        if not selected or not selected <= indexed.keys():
            raise AppError(422, "ARTIFACT_SELECTION_INVALID", "请选择当前修订中至少一个有效条目")
        skipped_unselected = len(indexed) - len(selected)
        committed_map = dict(art.committed_refs_json or {})
        revision_prefix = f"artifact:{art.id}:rev:{approved_revision}:item:"
        explicit_ids = {str(item) for item in (extra_options or {}).get("explicit_item_ids") or []}
        allow_partial = bool((extra_options or {}).get("allow_partial_commit"))
        results: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        staged_intent_ids: list[int] = []
        try:
            for idx, (item_id, item) in enumerate(indexed.items(), start=1):
                if item_id not in selected:
                    continue
                with Session(bind=db.connection(), join_transaction_mode="create_savepoint") as item_db:
                    try:
                        res_item = apply_one_commit(
                            item_db, auth, project_id, org_id, art, item_id, item, idx, committed_map, revision_prefix,
                            target_expected_versions or {}, extra_options or {}, explicit_ids, staged_intent_ids,
                        )
                        item_db.commit()
                        results.append(res_item)
                    except AppError as exc:
                        item_db.rollback()
                        if allow_partial and exc.status_code == 409:
                            conflicts.append({"item_id": item_id, "code": exc.code, "message": exc.message})
                            continue
                        raise
            ArtifactService._finalize_commit_records(
                db, auth, org_id, project_id, art, approved_revision, indexed, selected, committed_map, revision_prefix, results,
            )
            db.commit()
            for iid in staged_intent_ids:
                mark_file_intent_status(iid, "committed")
        except Exception as exc:
            db.rollback()
            if staged_intent_ids:
                compensate_file_intents(staged_intent_ids, reason=str(exc))
            raise
        return {
            "artifact_id": art.id, "approved_revision": approved_revision, "status": art.status,
            "committed": results, "conflicts": conflicts, "skipped_unselected": skipped_unselected,
        }
