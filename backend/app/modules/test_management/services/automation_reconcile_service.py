"""代码自动化遗留 pipeline:<id> 资产对账迁移与批量标签审核服务（C5）。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import column, func, select, table
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.modules.execution.models import TestResult
from app.modules.system.service import record_audit
from app.modules.test_management.asset_models import (
    AutomationIngestion,
    AutomationTest,
    TestCaseEvidenceReview,
    TestCaseExecutionLink,
)
from app.modules.test_management.models import TestCase

_PIPELINES = table("pipelines", column("id"), column("project_id"), column("repository_id"), column("local_project_id"), column("name"))


def _target_source_for_pipeline(pipe_row: Any) -> tuple[str | None, int | None, int | None]:
    if pipe_row is None:
        return None, None, None
    if pipe_row.repository_id is not None:
        return f"repo:{pipe_row.repository_id}", int(pipe_row.repository_id), pipe_row.local_project_id
    if pipe_row.local_project_id is not None:
        return f"local_project:{pipe_row.local_project_id}", None, int(pipe_row.local_project_id)
    return None, None, None


def _migrate_asset_links(db: Session, legacy: AutomationTest, target: AutomationTest) -> None:
    target_cases = set(db.scalars(select(TestCaseExecutionLink.case_id).where(
        TestCaseExecutionLink.asset_type == "automation_test", TestCaseExecutionLink.asset_id == target.id
    )).all())
    for lk in db.scalars(select(TestCaseExecutionLink).where(
        TestCaseExecutionLink.asset_type == "automation_test", TestCaseExecutionLink.asset_id == legacy.id
    )).all():
        if lk.case_id in target_cases:
            db.delete(lk)
        else:
            lk.asset_id = target.id
            lk.note = f"{lk.note}（由 {legacy.source_key} 归并迁移）"[:255]


def _reconcile_single_asset(
    db: Session,
    *,
    project_id: int,
    asset: AutomationTest,
    pipe_map: dict[int, Any],
    hist_cnt: int,
    dry_run: bool,
) -> tuple[str, dict[str, Any]]:
    """对单条遗留 pipeline:<id> 资产执行归并分析，dry_run=False 时落地修改。"""
    pid_str = asset.source_key.split(":", 1)[1]
    pipe_row = pipe_map.get(int(pid_str)) if pid_str.isdigit() else None
    target_key, repo_id, lp_id = _target_source_for_pipeline(pipe_row)
    if not target_key:
        return "unresolved", {
            "asset_id": asset.id, "source_key": asset.source_key, "canonical_key": asset.canonical_key,
            "historical_results": hist_cnt, "reason": "对应流水线未绑定仓库或本地项目，无法自动归并",
        }
    existing_target = db.scalar(select(AutomationTest).where(
        AutomationTest.project_id == project_id, AutomationTest.source_key == target_key,
        AutomationTest.framework == asset.framework, AutomationTest.canonical_key == asset.canonical_key,
        AutomationTest.parameter_key == asset.parameter_key, AutomationTest.id != asset.id,
    ))
    if existing_target is not None:
        if not dry_run:
            asset.status = "renamed"
            asset.alias_of_id = existing_target.id
            _migrate_asset_links(db, asset, existing_target)
        return "merge", {
            "legacy_asset_id": asset.id, "target_asset_id": existing_target.id,
            "from_source_key": asset.source_key, "to_source_key": target_key,
            "canonical_key": asset.canonical_key, "historical_results": hist_cnt,
        }
    if not dry_run:
        asset.source_key = target_key
        asset.source_repo_id = repo_id
        asset.source_local_project_id = lp_id
        db.flush()
    return "rekey", {
        "asset_id": asset.id, "from_source_key": asset.source_key, "to_source_key": target_key,
        "canonical_key": asset.canonical_key, "historical_results": hist_cnt,
    }


class AutomationReconcileService:
    """遗留 pipeline:<id> 资产干跑对账/事务迁移与标签链接安全批量审核。"""

    @staticmethod
    def reconcile_legacy_pipeline_assets(
        db: Session, auth: AuthContext, project_id: int, *, dry_run: bool = True
    ) -> dict[str, Any]:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        legacy_rows = list(db.scalars(select(AutomationTest).where(
            AutomationTest.project_id == project_id,
            AutomationTest.source_key.like("pipeline:%"),
            AutomationTest.status == "active",
        ).order_by(AutomationTest.id.asc())).all())
        pipe_ids = [int(r.source_key.split(":", 1)[1]) for r in legacy_rows if r.source_key.split(":", 1)[1].isdigit()]
        pipe_map = {
            int(p.id): p
            for p in db.execute(select(_PIPELINES).where(_PIPELINES.c.project_id == project_id, _PIPELINES.c.id.in_(pipe_ids))).all()
        } if pipe_ids else {}
        res_counts = dict(db.execute(
            select(TestResult.automation_test_id, func.count())
            .where(TestResult.project_id == project_id, TestResult.automation_test_id.in_([r.id for r in legacy_rows]))
            .group_by(TestResult.automation_test_id)
        ).all()) if legacy_rows else {}

        proposed_merges, proposed_rekeys, unresolved = [], [], []
        for asset in legacy_rows:
            kind, item = _reconcile_single_asset(
                db, project_id=project_id, asset=asset, pipe_map=pipe_map,
                hist_cnt=int(res_counts.get(asset.id, 0)), dry_run=dry_run,
            )
            {"merge": proposed_merges, "rekey": proposed_rekeys, "unresolved": unresolved}[kind].append(item)

        applied_merges = 0 if dry_run else len(proposed_merges)
        applied_rekeys = 0 if dry_run else len(proposed_rekeys)
        if not dry_run:
            record_audit(
                db, action="automation.reconcile_legacy", resource_type="project", resource_id=project_id,
                summary=f"归并遗留流水线代码资产：合并 {applied_merges} 项，重命名来源 {applied_rekeys} 项，未解决 {len(unresolved)} 项",
                actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
            )
            db.commit()
        return {
            "dry_run": dry_run, "scanned_legacy_assets": len(legacy_rows),
            "proposed_merges": proposed_merges, "proposed_rekeys": proposed_rekeys, "unresolved": unresolved,
            "applied_merges": applied_merges, "applied_rekeys": applied_rekeys,
        }

    @staticmethod
    def list_label_links(
        db: Session, auth: AuthContext, project_id: int, *, coverage_role: str | None = "partial"
    ) -> list[dict[str, Any]]:
        """列出由代码标签自动建立的绑定，用于人工批量审核确认。"""
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = (
            select(TestCaseExecutionLink, TestCase.title, AutomationTest.canonical_key, AutomationTest.source_key)
            .join(TestCase, TestCase.id == TestCaseExecutionLink.case_id)
            .join(AutomationTest, AutomationTest.id == TestCaseExecutionLink.asset_id)
            .where(
                TestCaseExecutionLink.project_id == project_id,
                TestCaseExecutionLink.asset_type == "automation_test",
                TestCaseExecutionLink.provenance == "label",
                TestCase.deleted_at.is_(None),
            )
            .order_by(TestCaseExecutionLink.id.desc())
            .limit(200)
        )
        if coverage_role:
            stmt = stmt.where(TestCaseExecutionLink.coverage_role == coverage_role)
        return [
            {
                "link_id": lk.id, "case_id": lk.case_id, "case_title": title,
                "asset_id": lk.asset_id, "canonical_key": ckey, "source_key": skey,
                "coverage_role": lk.coverage_role, "is_required": bool(lk.is_required), "note": lk.note,
            }
            for lk, title, ckey, skey in db.execute(stmt).all()
        ]

    @staticmethod
    def bulk_review_label_links(
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        link_ids: list[int],
        coverage_role: str,
        is_required: bool | None,
        reason: str = "经人工审核确认代码自动化覆盖范围",
    ) -> dict[str, Any]:
        """安全批量审核代码标签自动创建的绑定，并对精确最新结果落盘版本化审核记录（绝不静默提升）。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        ids = list(dict.fromkeys(link_ids))[:200]
        rows = list(db.scalars(select(TestCaseExecutionLink).where(
            TestCaseExecutionLink.project_id == project_id,
            TestCaseExecutionLink.asset_type == "automation_test",
            TestCaseExecutionLink.id.in_(ids),
        )).all()) if ids else []
        case_versions = {
            c.id: c.version
            for c in db.scalars(select(TestCase).where(TestCase.id.in_([lk.case_id for lk in rows]))).all()
        } if rows else {}
        asset_revs = {
            a.id: a.last_git_sha[:12]
            for a in db.scalars(select(AutomationTest).where(AutomationTest.id.in_([lk.asset_id for lk in rows]))).all()
        } if rows else {}
        reviewed_evidence_ids: list[int] = []
        clean_reason = (reason or "经人工审核确认代码自动化覆盖范围").strip()[:500]
        for lk in rows:
            lk.coverage_role = coverage_role
            if is_required is not None:
                lk.is_required = is_required
            lk.version = (lk.version or 1) + 1
            lk.note = f"经人工审核确认覆盖角色={coverage_role}"
            latest_res = db.scalar(
                select(TestResult)
                .where(
                    TestResult.project_id == project_id,
                    TestResult.automation_test_id == lk.asset_id,
                    TestResult.is_final.is_(True),
                )
                .order_by(TestResult.id.desc())
                .limit(1)
            )
            if latest_res is not None:
                db.add(
                    TestCaseEvidenceReview(
                        project_id=project_id,
                        case_id=lk.case_id,
                        link_id=lk.id,
                        link_version=lk.version,
                        result_id=latest_res.id,
                        case_version=case_versions.get(lk.case_id, 1),
                        asset_revision=asset_revs.get(lk.asset_id, lk.asset_revision or ""),
                        approved_coverage_role=coverage_role,
                        reason=clean_reason,
                        reviewed_by=auth.user_id,
                    )
                )
                reviewed_evidence_ids.append(latest_res.id)
        record_audit(
            db, action="automation.bulk_review_links", resource_type="project", resource_id=project_id,
            summary=f"批量审核代码自动化绑定 {len(rows)} 条，覆盖角色={coverage_role}（结果 {reviewed_evidence_ids[:10]}）",
            actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        db.commit()
        return {
            "updated": len(rows),
            "coverage_role": coverage_role,
            "reviewed_evidence_ids": reviewed_evidence_ids,
        }

    @staticmethod
    def list_ingestions(db: Session, auth: AuthContext, project_id: int, *, limit: int = 30) -> list[dict[str, Any]]:
        require_project_role(db, auth, project_id, min_role="viewer")
        rows = db.scalars(
            select(AutomationIngestion)
            .where(AutomationIngestion.project_id == project_id)
            .order_by(AutomationIngestion.id.desc())
            .limit(min(max(limit, 1), 100))
        ).all()
        return [
            {
                "id": r.id, "source_key": r.source_key, "run_identity": r.run_identity, "amendment_no": r.amendment_no,
                "run_id": r.run_id, "git_sha": r.git_sha, "branch": r.branch,
                "logical_count": r.logical_count, "attempt_count": r.attempt_count,
                "created_asset_count": r.created_asset_count, "unresolved": r.unresolved_json,
                "reconciliation": r.reconciliation_json, "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]
