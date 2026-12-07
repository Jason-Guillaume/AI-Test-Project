"""代码优先结果导入：稳定自动化身份、并发冲突安全入库、无歧义 case_key 映射与改名对账（C5）。

核心规则：
1. 资产身份为 (project_id, source_key, framework, canonical_key, parameter_key)，不含分支/SHA/流水线 ID；
2. 导入台账作用域为 (project_id, source_key, run_identity, amendment_no)：
   - 相同校验和重放返回原运行（deduplicated=True），并发重放捕获唯一键冲突不产生 500；
   - 不同校验和默认返回 409 INGESTION_PAYLOAD_CONFLICT，仅显式 allow_amendment=True 时创建修订批次；
3. case_key 映射要求项目内唯一活跃（未删除且未归档）用例；检测到 external_id 重复或 TC-{id} 歧义一律进入待对账队列；
4. 标签自动创建的绑定默认 coverage_role='partial'，完整覆盖须经人工审核显式提升。
"""
from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.execution.evidence_adapter import attach_evidence_envelope, build_evidence_envelope
from app.modules.execution.models import TestResult, TestRun
from app.modules.execution.service import ExecutionService
from app.modules.test_management.asset_models import AutomationIngestion, AutomationTest, TestCaseExecutionLink
from app.modules.test_management.models import TestCase
from app.modules.test_management.schemas.execution import AutomationIngestOut, AutomationTestOut
from app.modules.test_management.services.automation_result_parser import (
    PARSER_VERSION,
    ParsedAttempt,
    group_attempts,
    parse_result_upload,
)


def _upsert_assets(
    db: Session,
    project_id: int,
    source_key: str,
    groups: dict[tuple[str, str], list[ParsedAttempt]],
    git_sha: str,
    branch: str,
    *,
    source_repo_id: int | None = None,
    source_local_project_id: int | None = None,
) -> tuple[dict[tuple[str, str, str], AutomationTest], int]:
    canonicals = list({k[0] for k in groups})
    existing: dict[tuple[str, str, str], AutomationTest] = {}
    for start in range(0, len(canonicals), 500):
        for row in db.scalars(select(AutomationTest).where(
            AutomationTest.project_id == project_id, AutomationTest.source_key == source_key,
            AutomationTest.canonical_key.in_(canonicals[start:start + 500]),
        )).all():
            existing[(row.framework, row.canonical_key, row.parameter_key)] = row
    now = datetime.now(UTC)
    created = 0
    for key, attempts in groups.items():
        final = attempts[-1]
        asset_key = (final.framework, key[0], key[1])
        asset = existing.get(asset_key)
        if asset is None:
            asset = AutomationTest(
                project_id=project_id, source_key=source_key, source_repo_id=source_repo_id,
                source_local_project_id=source_local_project_id, canonical_key=key[0],
                parameter_key=key[1], framework=final.framework, first_seen_at=now,
            )
            try:
                with db.begin_nested():
                    db.add(asset)
                    db.flush()
                created += 1
            except IntegrityError:
                asset = db.scalar(select(AutomationTest).where(
                    AutomationTest.project_id == project_id, AutomationTest.source_key == source_key,
                    AutomationTest.framework == final.framework, AutomationTest.canonical_key == key[0],
                    AutomationTest.parameter_key == key[1],
                ))
                assert asset is not None
            existing[asset_key] = asset
        elif source_repo_id and asset.source_repo_id is None:
            asset.source_repo_id = source_repo_id
        elif source_local_project_id and asset.source_local_project_id is None:
            asset.source_local_project_id = source_local_project_id
        asset.display_name = final.display_name
        asset.source_path = final.source_path or asset.source_path
        asset.labels = {k: v for k, v in final.labels.items() if k != "case_key"}
        asset.explicit_case_keys = sorted({ck for a in attempts for ck in a.case_keys})
        asset.last_git_sha, asset.last_branch = git_sha or asset.last_git_sha, branch or asset.last_branch
        asset.last_status, asset.last_seen_at = final.status, now
    db.flush()
    return existing, created


def _resolve_case_key_candidates(
    db: Session, project_id: int, keys: set[str]
) -> tuple[dict[str, list[int]], dict[str, int], set[str]]:
    lowered = [k.lower() for k in keys]
    numeric = [int(k[3:]) for k in keys if k.upper().startswith("TC-") and k[3:].isdigit()]
    rows = db.scalars(select(TestCase).where(
        TestCase.project_id == project_id,
        TestCase.deleted_at.is_(None),
        or_(func.lower(TestCase.external_id).in_(lowered), TestCase.id.in_(numeric or [-1])),
    )).all()
    ext_map: dict[str, list[int]] = defaultdict(list)
    tc_map: dict[str, int] = {}
    archived_keys: set[str] = set()
    for c in rows:
        ext_norm = (c.external_id or "").strip().lower()
        tc_norm = f"tc-{c.id}"
        if c.archived_at is not None:
            if ext_norm:
                archived_keys.add(ext_norm)
            archived_keys.add(tc_norm)
            continue
        if ext_norm:
            ext_map[ext_norm].append(c.id)
        tc_map[tc_norm] = c.id
    return ext_map, tc_map, archived_keys


def _resolve_single_key(
    key: str, ext_map: dict[str, list[int]], tc_map: dict[str, int], archived_keys: set[str]
) -> tuple[int | None, str, list[int]]:
    lk = key.strip().lower()
    ext_hits = ext_map.get(lk, [])
    tc_hit = tc_map.get(lk)
    if len(ext_hits) > 1:
        return None, "duplicate_external_id", ext_hits
    if len(ext_hits) == 1 and tc_hit is not None and ext_hits[0] != tc_hit:
        return None, "tc_id_ambiguity", sorted({ext_hits[0], tc_hit})
    if len(ext_hits) == 1:
        return ext_hits[0], "", []
    if tc_hit is not None:
        return tc_hit, "", []
    if lk in archived_keys:
        return None, "archived_case", []
    return None, "not_found", []


def _map_case_keys(db: Session, project_id: int, assets: list[AutomationTest]) -> tuple[int, list[dict[str, Any]]]:
    """依据显式 case_key 标签建立绑定：冲突/歧义/归档/缺失入待对账队列；自动绑定默认 partial 须显式审核提升。"""
    keys = {k for a in assets for k in a.explicit_case_keys}
    if not keys:
        return 0, []
    ext_map, tc_map, archived_keys = _resolve_case_key_candidates(db, project_id, keys)
    linked = {(lk.case_id, lk.asset_id) for lk in db.scalars(select(TestCaseExecutionLink).where(
        TestCaseExecutionLink.project_id == project_id, TestCaseExecutionLink.asset_type == "automation_test",
        TestCaseExecutionLink.asset_id.in_([a.id for a in assets]),
    )).all()}
    created, unresolved = 0, []
    for asset in assets:
        for key in asset.explicit_case_keys:
            case_id, reason, candidates = _resolve_single_key(key, ext_map, tc_map, archived_keys)
            if case_id is None:
                entry: dict[str, Any] = {
                    "case_key": key, "automation_test_id": asset.id, "canonical_key": asset.canonical_key, "reason": reason,
                }
                if candidates:
                    entry["candidate_case_ids"] = candidates
                unresolved.append(entry)
            elif (case_id, asset.id) not in linked:
                db.add(TestCaseExecutionLink(
                    project_id=project_id, case_id=case_id, asset_type="automation_test", asset_id=asset.id,
                    asset_revision=asset.last_git_sha[:12], coverage_role="partial", is_required=False,
                    provenance="label", note=f"来自结果标签 case_key={key}（默认部分覆盖，待审核提升）"[:255],
                ))
                linked.add((case_id, asset.id))
                created += 1
    return created, unresolved


def record_attempts(
    db: Session,
    *,
    run: TestRun,
    project_id: int,
    source_key: str,
    attempts: list[ParsedAttempt],
    git_sha: str = "",
    branch: str = "",
    source_repo_id: int | None = None,
    source_local_project_id: int | None = None,
) -> tuple[int, int, int, int, list[dict]]:
    """把解析得到的尝试写入运行：每次尝试一行结果，仅最后一次 is_final；返回（逻辑数, 尝试数, 新资产数, 新绑定数, 待对账）。"""
    groups = group_attempts(attempts)
    assets, created = _upsert_assets(
        db, project_id, source_key, groups, git_sha, branch,
        source_repo_id=source_repo_id, source_local_project_id=source_local_project_id,
    )
    rows = []
    for key, items in groups.items():
        asset = assets[(items[-1].framework, key[0], key[1])]
        for idx, a in enumerate(items, start=1):
            is_final = idx == len(items)
            env = build_evidence_envelope(
                project_id=project_id, run_id=run.id, asset_type="automation_test", asset_id=asset.id,
                asset_revision=git_sha[:12], coverage_role="unknown", environment_id=run.environment_id,
                test_identity=f"{asset.framework}:{asset.canonical_key}[{asset.parameter_key}]",
                attempt_no=idx, is_final=is_final, provenance="code_automation", evidence_scope="code_test",
                reconciliation_conflict=a.reconciliation_conflict,
                extra={"source_format": a.source_format, "step_key": a.step_key, "shard_id": a.shard_id, "reconciliation_note": a.reconciliation_note},
            )
            metrics = attach_evidence_envelope(
                {
                    "canonical_key": asset.canonical_key, "parameter_key": asset.parameter_key,
                    "attempt_ref": a.attempt_ref, "framework": a.framework, "git_sha": git_sha,
                    "source_format": a.source_format, "reconciliation_conflict": a.reconciliation_conflict,
                    "reconciliation_note": a.reconciliation_note,
                },
                env,
            )
            rows.append(TestResult(
                run_id=run.id, project_id=project_id, case_title=a.display_name[:255], status=a.status, duration_ms=a.duration_ms,
                error_message=a.error_message, automation_test_id=asset.id, attempt_no=idx, is_final=is_final,
                metrics_json=metrics,
            ))
    db.add_all(rows)
    db.flush()
    mapped, unresolved = _map_case_keys(db, project_id, list({a.id: a for a in assets.values()}.values()))
    return len(groups), len(rows), created, mapped, unresolved


def _dedup_out(prior: AutomationIngestion) -> AutomationIngestOut:
    return AutomationIngestOut(
        ingestion_id=prior.id, run_id=prior.run_id, deduplicated=True, amendment_no=prior.amendment_no,
        logical_count=prior.logical_count, attempt_count=prior.attempt_count,
        created_asset_count=0, mapped_case_links=0, unresolved=prior.unresolved_json,
    )


class AutomationIngestService:
    @staticmethod
    def ingest_upload(
        db: Session, auth: AuthContext, project_id: int, *, filename: str, payload: bytes,
        source_key: str, run_identity: str, git_sha: str = "", branch: str = "", allow_amendment: bool = False,
    ) -> AutomationIngestOut:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        source_key, run_identity = source_key.strip()[:200], run_identity.strip()[:200]
        if not source_key or not run_identity:
            raise AppError(422, "AUTOMATION_SOURCE_REQUIRED", "必须提供来源标识与运行标识")
        checksum = hashlib.sha256(payload).hexdigest()
        existing_rows = list(db.scalars(select(AutomationIngestion).where(
            AutomationIngestion.project_id == project_id,
            AutomationIngestion.source_key == source_key,
            AutomationIngestion.run_identity == run_identity,
        ).order_by(AutomationIngestion.amendment_no.desc())).all())
        for prior in existing_rows:
            if prior.input_checksum == checksum:
                return _dedup_out(prior)
        if existing_rows and not allow_amendment:
            raise AppError(
                409, "INGESTION_PAYLOAD_CONFLICT",
                "同一来源与运行标识已导入过不同校验和的内容；如需提交版本修订请开启 allow_amendment",
            )
        amendment_no = (existing_rows[0].amendment_no + 1) if existing_rows else 0
        attempts = parse_result_upload(filename, payload)
        if not attempts:
            raise AppError(422, "AUTOMATION_RESULT_EMPTY", "结果文件中没有可识别的测试结果")
        run = ExecutionService.create_run(
            db, org_id=org_id, project_id=project_id, run_type="ci_import", user_id=auth.user_id,
            name=f"结果导入：{source_key} / {run_identity}" + (f" (修订 #{amendment_no})" if amendment_no else ""),
        )
        logical, total, created, mapped, unresolved = record_attempts(
            db, run=run, project_id=project_id, source_key=source_key, attempts=attempts, git_sha=git_sha, branch=branch,
        )
        ExecutionService.finalize_run(db, run, summary_extra={
            "source_key": source_key, "run_identity": run_identity, "amendment_no": amendment_no,
            "git_sha": git_sha, "branch": branch, "logical_count": logical, "attempt_count": total, "parser_version": PARSER_VERSION,
        })
        ledger = AutomationIngestion(
            project_id=project_id, source_key=source_key, run_identity=run_identity, amendment_no=amendment_no,
            input_checksum=checksum, parser_version=PARSER_VERSION, run_id=run.id, git_sha=git_sha, branch=branch,
            logical_count=logical, attempt_count=total, created_asset_count=created, unresolved_json=unresolved,
            created_by=auth.user_id,
        )
        db.add(ledger)
        try:
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            concurrent = db.scalar(select(AutomationIngestion).where(
                AutomationIngestion.project_id == project_id, AutomationIngestion.source_key == source_key,
                AutomationIngestion.run_identity == run_identity, AutomationIngestion.amendment_no == amendment_no,
            ))
            if concurrent is not None and concurrent.input_checksum == checksum:
                return _dedup_out(concurrent)
            raise AppError(409, "INGESTION_PAYLOAD_CONFLICT", "并发导入检测到相同运行标识的载荷冲突，请刷新后核对") from exc
        return AutomationIngestOut(
            ingestion_id=ledger.id, run_id=run.id, deduplicated=False, amendment_no=amendment_no,
            logical_count=logical, attempt_count=total, created_asset_count=created,
            mapped_case_links=mapped, unresolved=unresolved,
        )

    @staticmethod
    def list_tests(
        db: Session, auth: AuthContext, project_id: int, *, keyword: str | None, source_key: str | None, page: int, page_size: int
    ) -> tuple[list[AutomationTestOut], int]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(AutomationTest).where(AutomationTest.project_id == project_id)
        if keyword:
            pattern = f"%{keyword.strip()}%"
            stmt = stmt.where(or_(AutomationTest.canonical_key.ilike(pattern), AutomationTest.display_name.ilike(pattern)))
        if source_key:
            stmt = stmt.where(AutomationTest.source_key == source_key)
        total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = db.scalars(stmt.order_by(AutomationTest.id).offset((page - 1) * page_size).limit(page_size)).all()
        ids = [r.id for r in rows]
        links: dict[int, list[int]] = defaultdict(list)
        link_roles: dict[int, set[str]] = defaultdict(set)
        if ids:
            for lk in db.scalars(select(TestCaseExecutionLink).where(
                TestCaseExecutionLink.asset_type == "automation_test", TestCaseExecutionLink.asset_id.in_(ids)
            )).all():
                links[lk.asset_id].append(lk.case_id)
                link_roles[lk.asset_id].add(lk.coverage_role)
        latest_runs: dict[int, int] = {}
        if ids:
            for aid, rid in db.execute(
                select(TestResult.automation_test_id, func.max(TestResult.run_id))
                .where(TestResult.project_id == project_id, TestResult.automation_test_id.in_(ids))
                .group_by(TestResult.automation_test_id)
            ).all():
                if aid is not None and rid is not None:
                    latest_runs[int(aid)] = int(rid)
        out: list[AutomationTestOut] = []
        for r in rows:
            linked_ids = links.get(r.id, [])
            if r.status == "renamed":
                m_status = "renamed"
            elif linked_ids:
                m_status = "mapped_full" if "full" in link_roles.get(r.id, set()) else "mapped_partial_review"
            elif r.explicit_case_keys:
                m_status = "unresolved_case_key"
            else:
                m_status = "independent"
            out.append(AutomationTestOut.model_validate(r).model_copy(update={
                "linked_case_ids": linked_ids,
                "latest_run_id": latest_runs.get(r.id),
                "mapping_status": m_status,
            }))
        return out, total

    @staticmethod
    def mark_alias(db: Session, auth: AuthContext, project_id: int, test_id: int, target_id: int) -> AutomationTestOut:
        """改名/参数变化对账：旧身份标记为新身份的别名，绑定迁移到新身份，历史结果保留在旧身份上。"""
        require_project_role(db, auth, project_id, min_role="tester")
        old, new = (db.scalar(select(AutomationTest).where(AutomationTest.id == i, AutomationTest.project_id == project_id))
                    for i in (test_id, target_id))
        if old is None or new is None or old.id == new.id:
            raise AppError(404, "AUTOMATION_TEST_NOT_FOUND", "自动化测试不存在或目标无效")
        old.status, old.alias_of_id = "renamed", new.id
        existing = set(db.scalars(select(TestCaseExecutionLink.case_id).where(
            TestCaseExecutionLink.asset_type == "automation_test", TestCaseExecutionLink.asset_id == new.id)).all())
        for lk in db.scalars(select(TestCaseExecutionLink).where(
            TestCaseExecutionLink.asset_type == "automation_test", TestCaseExecutionLink.asset_id == old.id)).all():
            if lk.case_id in existing:
                db.delete(lk)
            else:
                lk.asset_id, lk.note = new.id, f"{lk.note}（由 #{old.id} 改名对账迁移）"[:255]
        db.commit()
        return AutomationTestOut.model_validate(old)
