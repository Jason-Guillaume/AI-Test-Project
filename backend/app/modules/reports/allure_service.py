"""真实 Allure 报告中心服务（接收真实 Allure Results 与 Allure 静态报告归档，严禁伪造 HTML）。

功能：
1. 接收上游执行器（Agent 02）上传的真实 Allure Results（含 *-result.json）或真实 Allure 静态报告 zip 包；
2. 严格校验产物结构（防伪造 HTML、防 Zip Slip 目录穿越、大小上限）；
3. 支持受控在线静态查看、历史版本管理、访问控制、下载归档与磁盘存储清理。
"""
from __future__ import annotations

import io
import json
import shutil
import uuid
import zipfile
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.pagination import PaginatedResponse
from app.core.storage import (
    ALLURE_DEDICATED_PREFIX,
    get_allure_reports_root,
    resolve_allure_bundle_dir,
    resolve_artifact_path,
)
from app.modules.execution.models import Artifact
from app.modules.execution.service import ExecutionService
from app.modules.reports.allure_delivery import (
    ResolvedAllureAsset,
    authorize_project_allure_access,
    authorize_public_allure_access,
    generate_gzip_sidecars,
    invalidate_allure_auth_cache,
    resolve_allure_asset_file,
)
from app.modules.reports.models import AllureReportVersion, PublicReport, Report
from app.modules.reports.schemas import AllureCleanupRequest, AllureCleanupResult, AllureVersionOut
from app.modules.system.service import record_audit

MAX_ALLURE_ARCHIVE_BYTES = 50 * 1024 * 1024  # 单个 Allure 归档上限 50MB
MAX_ALLURE_EXTRACTED_FILES = 5000


def _escape_like(keyword: str) -> str:
    escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _parse_date_bound(raw: str | None, *, end_of_day: bool) -> datetime | None:
    if not raw or not raw.strip():
        return None
    text = raw.strip()
    try:
        if len(text) == 10 and text[4] == "-" and text[7] == "-":
            d = datetime.strptime(text, "%Y-%m-%d").date()
            return datetime.combine(d, time.max if end_of_day else time.min, tzinfo=UTC)
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError as exc:
        raise AppError(422, "INVALID_DATE_FILTER", f"日期筛选格式无效：{raw}") from exc


def _enrich_allure_versions(db: Session, project_id: int, rows: list[AllureReportVersion]) -> list[AllureVersionOut]:
    """批量补齐关联报告标题、在线访问地址与有效公开分享链接（固定 2 次 SQL 查询）。"""
    if not rows:
        return []
    rep_ids = list({r.report_id for r in rows if r.report_id is not None})
    titles: dict[int, str] = {}
    shares: dict[int, PublicReport] = {}
    if rep_ids:
        for rid, title in db.execute(
            select(Report.id, Report.title).where(Report.project_id == project_id, Report.id.in_(rep_ids), Report.deleted_at.is_(None))
        ).all():
            titles[int(rid)] = str(title)
        now = datetime.now(UTC)
        for pub in db.scalars(
            select(PublicReport)
            .where(PublicReport.report_id.in_(rep_ids), PublicReport.revoked_at.is_(None), PublicReport.expires_at > now)
            .order_by(PublicReport.id.desc())
        ).all():
            shares.setdefault(pub.report_id, pub)
    out: list[AllureVersionOut] = []
    for v in rows:
        item = AllureVersionOut.model_validate(v)
        item.report_title = titles.get(v.report_id, "") if v.report_id else ""
        entry = (v.entry_file or "index.html").lstrip("/")
        if v.source_type == "allure_static_bundle" and not v.is_cleaned and v.extracted_rel_dir:
            item.view_url = f"/api/v1/projects/{project_id}/allure-reports/{v.id}/view/{entry}"
        pub = shares.get(v.report_id) if v.report_id else None
        if pub is not None:
            item.share_token = pub.share_token
            item.share_expires_at = pub.expires_at
            item.share_url = (
                f"/api/v1/public/reports/{pub.share_token}/allure/{v.id}/view/{entry}"
                if item.view_url
                else f"/api/v1/public/reports/{pub.share_token}"
            )
        out.append(item)
    return out


class AllureReportService:
    """真实 Allure 报告版本管理、受控预览、下载与存储清理服务。"""

    @staticmethod
    def _next_version_no(db: Session, project_id: int, report_id: int | None) -> int:
        stmt = select(func.max(AllureReportVersion.version_no)).where(AllureReportVersion.project_id == project_id)
        if report_id is not None:
            stmt = stmt.where(AllureReportVersion.report_id == report_id)
        current_max = db.scalar(stmt) or 0
        return int(current_max) + 1

    @staticmethod
    def _validate_zip_members(zf: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
        infos = zf.infolist()
        if not infos:
            raise AppError(400, "EMPTY_ALLURE_ARCHIVE", "Allure 归档为空")
        if len(infos) > MAX_ALLURE_EXTRACTED_FILES:
            raise AppError(400, "ALLURE_ARCHIVE_TOO_MANY_FILES", "Allure 归档文件数量超出安全上限")
        for info in infos:
            name = info.filename
            if name.startswith("/") or ".." in Path(name).parts:
                raise AppError(400, "UNSAFE_ARCHIVE_PATH", f"检测到非法压缩包路径（Zip Slip 拦截）：{name}")
        return infos

    @staticmethod
    def _parse_allure_results_zip(zf: zipfile.ZipFile, infos: list[zipfile.ZipInfo]) -> dict:
        result_files = [i for i in infos if not i.is_dir() and i.filename.endswith("-result.json")]
        if not result_files:
            raise AppError(400, "INVALID_ALLURE_RESULTS", "未在归档中发现真实 Allure 结果文件（*-result.json）")
        counts = {"passed": 0, "failed": 0, "broken": 0, "skipped": 0, "unknown": 0}
        total_duration_ms = 0
        for info in result_files:
            try:
                data = json.loads(zf.read(info).decode("utf-8"))
            except Exception as exc:  # noqa: BLE001
                raise AppError(400, "INVALID_ALLURE_RESULT_JSON", f"Allure 结果 JSON 解析失败（{info.filename}）：{exc}") from exc
            if not isinstance(data, dict) or "name" not in data or "status" not in data:
                raise AppError(400, "INVALID_ALLURE_RESULT_SCHEMA", f"Allure 结果文件缺少必填字段（{info.filename}）")
            st = str(data.get("status", "unknown")).lower()
            counts[st if st in counts else "unknown"] += 1
            start_ts = int(data.get("start") or 0)
            stop_ts = int(data.get("stop") or 0)
            if stop_ts >= start_ts:
                total_duration_ms += stop_ts - start_ts

        return {
            "total": sum(counts.values()), "passed": counts["passed"], "failed": counts["failed"],
            "broken": counts["broken"], "skipped": counts["skipped"], "unknown": counts["unknown"],
            "duration_ms": total_duration_ms, "result_files_count": len(result_files),
        }

    @staticmethod
    def _extract_static_bundle(zf: zipfile.ZipFile, infos: list[zipfile.ZipInfo], project_id: int) -> tuple[str, str, dict]:
        """校验真实 Allure 静态报告包特征并安全解压至受控目录。"""
        file_paths = [i.filename.lstrip("./") for i in infos if not i.is_dir()]
        index_candidates = [p for p in file_paths if p == "index.html" or p.endswith("/index.html")]
        if not index_candidates:
            raise AppError(400, "INVALID_ALLURE_BUNDLE", "Allure 静态报告归档缺少 index.html")
        # 校验真实 Allure 静态报告结构（必须包含 widgets/summary.json 或 data/ 或 app.js，严禁伪造单页 HTML）
        if not any(("/widgets/" in f"/{p}" or "/data/" in f"/{p}" or p.endswith("app.js")) for p in file_paths):
            raise AppError(400, "FORGED_ALLURE_HTML_REJECTED", "拒绝非真实 Allure 静态报告包：缺少 Allure 标准 widgets/、data/ 或 app.js 静态结构")

        entry_file = min(index_candidates, key=len)
        sub_rel = (Path(f"project_{project_id}") / "upload" / uuid.uuid4().hex[:16]).as_posix()
        rel_dir = f"{ALLURE_DEDICATED_PREFIX}{sub_rel}"
        root = get_allure_reports_root()
        staging_dir, target_dir = (root / f".staging_{uuid.uuid4().hex[:12]}").resolve(), (root / sub_rel).resolve()
        if not target_dir.is_relative_to(root) or not staging_dir.is_relative_to(root):
            raise AppError(400, "UNSAFE_STORAGE_PATH", "非法解压目标路径")
        staging_dir.mkdir(parents=True, exist_ok=True)

        summary_json: dict = {"file_count": len(file_paths)}
        try:
            for info in infos:
                if info.is_dir():
                    continue
                clean_rel = info.filename.lstrip("./")
                dest = (staging_dir / clean_rel).resolve()
                if not dest.is_relative_to(staging_dir):
                    raise AppError(400, "UNSAFE_ARCHIVE_PATH", f"解压路径越界拦截：{info.filename}")
                dest.parent.mkdir(parents=True, exist_ok=True)
                data = zf.read(info)
                dest.write_bytes(data)
                if clean_rel.endswith("widgets/summary.json"):
                    try:
                        parsed = json.loads(data.decode("utf-8"))
                        if isinstance(parsed, dict):
                            summary_json.update(parsed)
                    except Exception:  # noqa: BLE001
                        pass
            generate_gzip_sidecars(staging_dir)
            target_dir.parent.mkdir(parents=True, exist_ok=True)
            staging_dir.rename(target_dir)
        except Exception:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise
        return rel_dir, entry_file, summary_json

    @staticmethod
    def _process_allure_zip(content: bytes, source_type: str, project_id: int) -> tuple[str, str, dict]:
        """校验并解析/解压 Allure zip 归档，返回解压相对目录、入口文件与摘要。"""
        try:
            zf = zipfile.ZipFile(io.BytesIO(content))
        except zipfile.BadZipFile as exc:
            raise AppError(400, "INVALID_ZIP_ARCHIVE", f"无效的 zip 归档文件：{exc}") from exc
        with zf:
            infos = AllureReportService._validate_zip_members(zf)
            if source_type == "allure_results":
                return "", "index.html", AllureReportService._parse_allure_results_zip(zf, infos)
            return AllureReportService._extract_static_bundle(zf, infos, project_id)

    @staticmethod
    def upload_allure_archive(
        db: Session, auth: AuthContext, project_id: int, *, source_type: str, filename: str,
        content: bytes, report_id: int | None = None, run_id: int | None = None,
    ) -> AllureVersionOut:
        """接收上游真实 Allure Results 或 Allure 静态报告 zip 归档并创建历史版本。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        if source_type not in {"allure_results", "allure_static_bundle"}:
            raise AppError(400, "INVALID_ALLURE_SOURCE_TYPE", "source_type 必须为 allure_results 或 allure_static_bundle")
        if not content or len(content) > MAX_ALLURE_ARCHIVE_BYTES:
            raise AppError(400, "INVALID_ARCHIVE_SIZE", "Allure 归档为空或超过 50MB 上限")
        report: Report | None = None
        if report_id is not None:
            report = db.scalar(select(Report).where(Report.id == report_id, Report.project_id == project_id, Report.deleted_at.is_(None)))
            if report is None:
                raise AppError(404, "REPORT_NOT_FOUND", "关联报告不存在")
            run_id = run_id or report.run_id

        extracted_rel_dir, entry_file, summary_json = AllureReportService._process_allure_zip(content, source_type, project_id)
        artifact = ExecutionService.save_artifact(
            db, project_id=project_id, run_id=run_id, kind="allure",
            filename=filename or f"{source_type}.zip", content=content, content_type="application/zip",
        )
        version_no = AllureReportService._next_version_no(db, project_id, report_id)
        version = AllureReportVersion(
            project_id=project_id, report_id=report_id, run_id=run_id, version_no=version_no,
            source_type=source_type, results_artifact_id=artifact.id if source_type == "allure_results" else None,
            bundle_artifact_id=artifact.id if source_type == "allure_static_bundle" else None,
            extracted_rel_dir=extracted_rel_dir, entry_file=entry_file,
            summary_json=summary_json, size_bytes=artifact.size_bytes, created_by=auth.user_id,
        )
        db.add(version)
        db.flush()
        if report is not None:
            report.allure_artifact_id = artifact.id

        record_audit(
            db, action="allure_report.upload", resource_type="allure_report_version", resource_id=version.id,
            summary=f"上传真实 Allure 产物 v{version_no}（{source_type}）",
            actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        db.commit()
        db.refresh(version)
        return _enrich_allure_versions(db, project_id, [version])[0]

    @staticmethod
    def list_versions(
        db: Session, auth: AuthContext, project_id: int, *, report_id: int | None = None
    ) -> list[AllureVersionOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(AllureReportVersion).where(AllureReportVersion.project_id == project_id)
        if report_id is not None:
            stmt = stmt.where(AllureReportVersion.report_id == report_id)
        rows = list(db.scalars(stmt.order_by(AllureReportVersion.created_at.desc(), AllureReportVersion.id.desc()).limit(100)).all())
        return _enrich_allure_versions(db, project_id, rows)

    @staticmethod
    def list_versions_paged(
        db: Session, auth: AuthContext, project_id: int, *,
        page: int = 1, page_size: int = 20, report_id: int | None = None,
        pipeline_id: int | None = None, run_id: int | None = None, source_type: str | None = None,
        include_cleaned: bool = True, date_from: str | None = None, date_to: str | None = None, keyword: str | None = None,
    ) -> PaginatedResponse[AllureVersionOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(AllureReportVersion).where(AllureReportVersion.project_id == project_id)
        for col, val in ((AllureReportVersion.report_id, report_id), (AllureReportVersion.pipeline_id, pipeline_id), (AllureReportVersion.run_id, run_id)):
            if val is not None:
                stmt = stmt.where(col == val)
        if source_type and source_type.strip():
            stmt = stmt.where(AllureReportVersion.source_type == source_type.strip())
        if not include_cleaned:
            stmt = stmt.where(AllureReportVersion.is_cleaned.is_(False))
        start_dt, end_dt = _parse_date_bound(date_from, end_of_day=False), _parse_date_bound(date_to, end_of_day=True)
        if start_dt is not None:
            stmt = stmt.where(AllureReportVersion.created_at >= start_dt)
        if end_dt is not None:
            stmt = stmt.where(AllureReportVersion.created_at <= end_dt)
        if keyword and keyword.strip():
            pat = _escape_like(keyword.strip())
            rep_ids = select(Report.id).where(Report.project_id == project_id, Report.deleted_at.is_(None), Report.title.ilike(pat, escape="\\"))
            stmt = stmt.where(or_(AllureReportVersion.entry_file.ilike(pat, escape="\\"), AllureReportVersion.source_type.ilike(pat, escape="\\"), AllureReportVersion.report_id.in_(rep_ids)))
        total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
        rows = list(db.scalars(stmt.order_by(AllureReportVersion.created_at.desc(), AllureReportVersion.id.desc()).offset((page - 1) * page_size).limit(page_size)).all())
        return PaginatedResponse(items=_enrich_allure_versions(db, project_id, rows), total=total, page=page, page_size=page_size)

    @staticmethod
    def resolve_static_asset_descriptor(
        db: Session, auth: AuthContext | None, *, project_id: int | None = None,
        version_id: int, asset_path: str = "", public_share_token: str | None = None,
    ) -> ResolvedAllureAsset:
        """受控解析 Allure 静态报告文件描述符（单次关联鉴权 + 安全路径校验 + 卸载元数据）。"""
        if public_share_token:
            grant = authorize_public_allure_access(db, version_id=version_id, share_token=public_share_token)
        else:
            if auth is None or project_id is None:
                raise AppError(404, "ALLURE_VERSION_NOT_FOUND", "Allure 报告版本不存在")
            grant = authorize_project_allure_access(db, auth, project_id=project_id, version_id=version_id)
        return resolve_allure_asset_file(grant, asset_path=asset_path)

    @staticmethod
    def resolve_static_asset(
        db: Session, auth: AuthContext | None, *, project_id: int | None = None,
        version_id: int, asset_path: str = "", public_share_token: str | None = None,
    ) -> tuple[Path, str]:
        """兼容入口：受控解析 Allure 静态报告文件绝对路径与 MIME 类型。"""
        asset = AllureReportService.resolve_static_asset_descriptor(
            db, auth, project_id=project_id, version_id=version_id, asset_path=asset_path, public_share_token=public_share_token,
        )
        return asset.abs_path, asset.media_type

    @staticmethod
    def download_archive(db: Session, auth: AuthContext, project_id: int, version_id: int) -> tuple[Artifact, Path]:
        require_project_role(db, auth, project_id, min_role="viewer")
        version = db.scalar(select(AllureReportVersion).where(AllureReportVersion.id == version_id, AllureReportVersion.project_id == project_id))
        if version is None or version.is_cleaned:
            raise AppError(404, "ALLURE_VERSION_NOT_FOUND", "Allure 报告版本不存在或已清理")
        art_id = version.bundle_artifact_id or version.results_artifact_id
        if art_id is None:
            raise AppError(404, "ARTIFACT_NOT_FOUND", "未关联 Allure 归档文件")
        art = db.get(Artifact, art_id)
        if art is None:
            raise AppError(404, "ARTIFACT_NOT_FOUND", "归档产物不存在")
        path = resolve_artifact_path(art.storage_path)
        if not path.exists():
            raise AppError(404, "ARTIFACT_FILE_MISSING", "归档文件已不存在")
        return art, path

    @staticmethod
    def _unlink_version_files(db: Session, v: AllureReportVersion) -> None:
        if v.extracted_rel_dir:
            try:
                extracted_dir, _ = resolve_allure_bundle_dir(v.extracted_rel_dir)
                if extracted_dir.exists():
                    shutil.rmtree(extracted_dir, ignore_errors=True)
            except ValueError:
                pass
        for art_id in (v.bundle_artifact_id, v.results_artifact_id):
            art = db.get(Artifact, art_id) if art_id is not None else None
            if art is None:
                continue
            try:
                p = resolve_artifact_path(art.storage_path)
                if p.exists():
                    p.unlink(missing_ok=True)
            except ValueError:
                pass

    @staticmethod
    def cleanup_storage(db: Session, auth: AuthContext, project_id: int, body: AllureCleanupRequest) -> AllureCleanupResult:
        """清理历史 Allure 解压目录与归档文件，释放受控磁盘空间。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        versions = db.scalars(
            select(AllureReportVersion)
            .where(AllureReportVersion.project_id == project_id, AllureReportVersion.is_cleaned.is_(False))
            .order_by(AllureReportVersion.id.desc())
        ).all()
        now = datetime.now(UTC)
        cutoff = now - timedelta(days=body.older_than_days)
        cleaned_count, freed_bytes = 0, 0
        for v in versions[body.keep_latest_versions :]:
            if body.older_than_days > 0 and v.created_at > cutoff:
                continue
            if v.report_id is not None and v.source_type == "allure_static_bundle":
                if db.scalar(select(PublicReport.id).where(PublicReport.report_id == v.report_id, PublicReport.revoked_at.is_(None), PublicReport.expires_at > now)) is not None:
                    continue
            AllureReportService._unlink_version_files(db, v)
            v.is_cleaned, v.cleaned_at = True, now
            cleaned_count += 1
            freed_bytes += v.size_bytes
            invalidate_allure_auth_cache(version_id=v.id, report_id=v.report_id)
        if cleaned_count > 0:
            record_audit(
                db, action="allure_report.cleanup", resource_type="allure_report_version", resource_id=project_id,
                summary=f"清理历史 Allure 报告 {cleaned_count} 个版本，释放 {freed_bytes} 字节",
                actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
            )
            db.commit()
        return AllureCleanupResult(cleaned_versions=cleaned_count, freed_bytes=freed_bytes)
