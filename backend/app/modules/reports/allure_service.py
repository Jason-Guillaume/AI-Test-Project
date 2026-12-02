"""真实 Allure 报告中心服务（接收真实 Allure Results 与 Allure 静态报告归档，严禁伪造 HTML）。

功能：
1. 接收上游执行器（Agent 02）上传的真实 Allure Results（含 *-result.json）或真实 Allure 静态报告 zip 包；
2. 严格校验产物结构（防伪造 HTML、防 Zip Slip 目录穿越、大小上限）；
3. 支持受控在线静态查看、历史版本管理、访问控制、下载归档与磁盘存储清理。
"""
from __future__ import annotations

import io
import json
import mimetypes
import shutil
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.storage import get_storage_root, resolve_artifact_path
from app.modules.execution.models import Artifact
from app.modules.execution.service import ExecutionService
from app.modules.reports.models import AllureReportVersion, PublicReport, Report
from app.modules.reports.schemas import AllureCleanupRequest, AllureCleanupResult, AllureVersionOut
from app.modules.system.service import record_audit

MAX_ALLURE_ARCHIVE_BYTES = 50 * 1024 * 1024  # 单个 Allure 归档上限 50MB
MAX_ALLURE_EXTRACTED_FILES = 5000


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

        total = sum(counts.values())
        return {
            "total": total,
            "passed": counts["passed"],
            "failed": counts["failed"],
            "broken": counts["broken"],
            "skipped": counts["skipped"],
            "unknown": counts["unknown"],
            "duration_ms": total_duration_ms,
            "result_files_count": len(result_files),
        }

    @staticmethod
    def _extract_static_bundle(
        zf: zipfile.ZipFile, infos: list[zipfile.ZipInfo], project_id: int
    ) -> tuple[str, str, dict]:
        """校验真实 Allure 静态报告包特征并安全解压至受控目录。"""
        file_paths = [i.filename.lstrip("./") for i in infos if not i.is_dir()]
        index_candidates = [p for p in file_paths if p == "index.html" or p.endswith("/index.html")]
        if not index_candidates:
            raise AppError(400, "INVALID_ALLURE_BUNDLE", "Allure 静态报告归档缺少 index.html")
        # 校验真实 Allure 静态报告结构（必须包含 widgets/summary.json 或 data/ 或 app.js，严禁伪造单页 HTML）
        has_allure_structure = any(
            ("/widgets/" in f"/{p}" or "/data/" in f"/{p}" or p.endswith("app.js"))
            for p in file_paths
        )
        if not has_allure_structure:
            raise AppError(
                400,
                "FORGED_ALLURE_HTML_REJECTED",
                "拒绝非真实 Allure 静态报告包：缺少 Allure 标准 widgets/、data/ 或 app.js 静态结构",
            )

        entry_file = min(index_candidates, key=len)
        rel_dir = (Path(f"project_{project_id}") / "allure_extracted" / uuid.uuid4().hex[:16]).as_posix()
        root = get_storage_root()
        target_dir = (root / rel_dir).resolve()
        if not str(target_dir).startswith(str(root)):
            raise AppError(400, "UNSAFE_STORAGE_PATH", "非法解压目标路径")
        target_dir.mkdir(parents=True, exist_ok=True)

        summary_json: dict = {"file_count": len(file_paths)}
        for info in infos:
            if info.is_dir():
                continue
            clean_rel = info.filename.lstrip("./")
            dest = (target_dir / clean_rel).resolve()
            if not str(dest).startswith(str(target_dir)):
                shutil.rmtree(target_dir, ignore_errors=True)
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
        db: Session,
        auth: AuthContext,
        project_id: int,
        *,
        source_type: str,
        filename: str,
        content: bytes,
        report_id: int | None = None,
        run_id: int | None = None,
    ) -> AllureVersionOut:
        """接收上游真实 Allure Results 或 Allure 静态报告 zip 归档并创建历史版本。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        if source_type not in {"allure_results", "allure_static_bundle"}:
            raise AppError(400, "INVALID_ALLURE_SOURCE_TYPE", "source_type 必须为 allure_results 或 allure_static_bundle")
        if not content or len(content) > MAX_ALLURE_ARCHIVE_BYTES:
            raise AppError(400, "INVALID_ARCHIVE_SIZE", "Allure 归档为空或超过 50MB 上限")

        report: Report | None = None
        if report_id is not None:
            report = db.scalar(
                select(Report).where(Report.id == report_id, Report.project_id == project_id, Report.deleted_at.is_(None))
            )
            if report is None:
                raise AppError(404, "REPORT_NOT_FOUND", "关联报告不存在")
            run_id = run_id or report.run_id

        extracted_rel_dir, entry_file, summary_json = AllureReportService._process_allure_zip(
            content, source_type, project_id
        )
        artifact = ExecutionService.save_artifact(
            db,
            project_id=project_id,
            run_id=run_id,
            kind="allure",
            filename=filename or f"{source_type}.zip",
            content=content,
            content_type="application/zip",
        )
        version_no = AllureReportService._next_version_no(db, project_id, report_id)
        version = AllureReportVersion(
            project_id=project_id,
            report_id=report_id,
            run_id=run_id,
            version_no=version_no,
            source_type=source_type,
            results_artifact_id=artifact.id if source_type == "allure_results" else None,
            bundle_artifact_id=artifact.id if source_type == "allure_static_bundle" else None,
            extracted_rel_dir=extracted_rel_dir,
            entry_file=entry_file,
            summary_json=summary_json,
            size_bytes=artifact.size_bytes,
            created_by=auth.user_id,
        )
        db.add(version)
        db.flush()
        if report is not None:
            report.allure_artifact_id = artifact.id

        record_audit(
            db,
            action="allure_report.upload",
            resource_type="allure_report_version",
            resource_id=version.id,
            summary=f"上传真实 Allure 产物 v{version_no}（{source_type}）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(version)
        return AllureVersionOut.model_validate(version)

    @staticmethod
    def list_versions(
        db: Session, auth: AuthContext, project_id: int, *, report_id: int | None = None
    ) -> list[AllureVersionOut]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(AllureReportVersion).where(AllureReportVersion.project_id == project_id)
        if report_id is not None:
            stmt = stmt.where(AllureReportVersion.report_id == report_id)
        rows = db.scalars(stmt.order_by(AllureReportVersion.id.desc()).limit(100)).all()
        return [AllureVersionOut.model_validate(v) for v in rows]

    @staticmethod
    def resolve_static_asset(
        db: Session,
        auth: AuthContext | None,
        *,
        project_id: int | None = None,
        version_id: int,
        asset_path: str = "",
        public_share_token: str | None = None,
    ) -> tuple[Path, str]:
        """受控解析 Allure 静态报告文件（支持登录项目权限或有效公开报告分享令牌）。"""
        version = db.get(AllureReportVersion, version_id)
        if version is None or version.is_cleaned:
            raise AppError(404, "ALLURE_VERSION_NOT_FOUND", "Allure 报告版本不存在或已被清理")

        if public_share_token:
            pub = db.scalar(select(PublicReport).where(PublicReport.share_token == public_share_token))
            if pub is None or pub.revoked_at is not None or pub.expires_at <= datetime.now(UTC):
                raise AppError(404, "PUBLIC_REPORT_INVALID", "公开报告分享链接无效或已过期")
            rep = db.scalar(select(Report).where(Report.id == pub.report_id, Report.deleted_at.is_(None)))
            if rep is None:
                raise AppError(404, "PUBLIC_REPORT_NOT_FOUND", "关联报告不存在或已删除")
            if version.report_id != pub.report_id:
                raise AppError(404, "ALLURE_VERSION_NOT_FOUND", "该 Allure 版本不属于当前分享报告")
        else:
            if auth is None or project_id is None or version.project_id != project_id:
                raise AppError(404, "ALLURE_VERSION_NOT_FOUND", "Allure 报告版本不存在")
            require_project_role(db, auth, project_id, min_role="viewer")

        if version.source_type != "allure_static_bundle" or not version.extracted_rel_dir:
            raise AppError(400, "ALLURE_NOT_STATIC_BUNDLE", "该版本为原始 Allure Results，无可在线预览的静态 HTML 包")

        base_dir = resolve_artifact_path(version.extracted_rel_dir).resolve()
        rel_asset = asset_path.strip("/") or version.entry_file
        if "\x00" in rel_asset or Path(rel_asset).is_absolute() or ".." in Path(rel_asset).parts:
            raise AppError(400, "UNSAFE_ASSET_PATH", "非法静态资源路径")
        candidate = base_dir / rel_asset
        # 逐级检查符号链接，防止目录或文件符号链接逃逸
        cur = base_dir
        for part in Path(rel_asset).parts:
            cur = cur / part
            if cur.is_symlink() and not cur.resolve().is_relative_to(base_dir):
                raise AppError(403, "SYMLINK_ESCAPE_BLOCKED", "检测到非法符号链接逃逸")
        target = candidate.resolve()
        if not target.is_relative_to(base_dir) or not target.exists() or not target.is_file():
            raise AppError(404, "ALLURE_ASSET_NOT_FOUND", "Allure 静态报告资源不存在")
        mime, _ = mimetypes.guess_type(str(target))
        return target, mime or "application/octet-stream"

    @staticmethod
    def download_archive(
        db: Session, auth: AuthContext, project_id: int, version_id: int
    ) -> tuple[Artifact, Path]:
        require_project_role(db, auth, project_id, min_role="viewer")
        version = db.scalar(
            select(AllureReportVersion).where(
                AllureReportVersion.id == version_id,
                AllureReportVersion.project_id == project_id,
            )
        )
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
    def cleanup_storage(
        db: Session, auth: AuthContext, project_id: int, body: AllureCleanupRequest
    ) -> AllureCleanupResult:
        """清理历史 Allure 解压目录与归档文件，释放受控磁盘空间。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="owner")
        versions = db.scalars(
            select(AllureReportVersion)
            .where(AllureReportVersion.project_id == project_id, AllureReportVersion.is_cleaned.is_(False))
            .order_by(AllureReportVersion.id.desc())
        ).all()

        cutoff = datetime.now(UTC) - timedelta(days=body.older_than_days)
        candidates = versions[body.keep_latest_versions :]
        cleaned_count = 0
        freed_bytes = 0
        now = datetime.now(UTC)

        for v in candidates:
            if body.older_than_days > 0 and v.created_at > cutoff:
                continue
            # 保护存在有效公开分享链接的静态报告版本，防止在线链接失效
            if v.report_id is not None and v.source_type == "allure_static_bundle":
                active_share = db.scalar(
                    select(PublicReport.id).where(
                        PublicReport.report_id == v.report_id,
                        PublicReport.revoked_at.is_(None),
                        PublicReport.expires_at > now,
                    )
                )
                if active_share is not None:
                    continue
            if v.extracted_rel_dir:
                try:
                    extracted_dir = resolve_artifact_path(v.extracted_rel_dir)
                    if extracted_dir.exists():
                        shutil.rmtree(extracted_dir, ignore_errors=True)
                except ValueError:
                    pass
            for art_id in (v.bundle_artifact_id, v.results_artifact_id):
                if art_id is None:
                    continue
                art = db.get(Artifact, art_id)
                if art is not None:
                    try:
                        p = resolve_artifact_path(art.storage_path)
                        if p.exists():
                            p.unlink(missing_ok=True)
                    except ValueError:
                        pass
            v.is_cleaned = True
            v.cleaned_at = now
            cleaned_count += 1
            freed_bytes += v.size_bytes

        if cleaned_count > 0:
            record_audit(
                db,
                action="allure_report.cleanup",
                resource_type="allure_report_version",
                resource_id=project_id,
                summary=f"清理历史 Allure 报告 {cleaned_count} 个版本，释放 {freed_bytes} 字节",
                actor_user_id=auth.user_id,
                actor_username=auth.username,
                organization_id=org_id,
                project_id=project_id,
            )
            db.commit()

        return AllureCleanupResult(cleaned_versions=cleaned_count, freed_bytes=freed_bytes)
