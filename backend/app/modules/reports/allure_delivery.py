"""Allure 静态报告受控交付、单次关联鉴权与 Nginx X-Accel-Redirect 卸载模块。

核心安全与性能不变量：
1. 公开链接鉴权采用单次关联查询（AllureReportVersion + Report + PublicReport），未命中缓存时仅 1 次 SQL；
2. 静态资源路径严格校验规范根目录边界与逐级符号链接防逃逸；X-Accel-Redirect 内部 URI 仅从规范化文件路径生成；
3. 所有 304 条件协商均在完整鉴权通过后执行；敏感测试数据与入口 HTML 强制 private, no-store，
   仅非敏感 Allure UI 框架静态资源允许 private, no-cache, must-revalidate。
"""
from __future__ import annotations

import gzip
import mimetypes
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import formatdate, parsedate_to_datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import Request, Response
from fastapi.responses import FileResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.storage import get_allure_reports_root, resolve_allure_bundle_dir
from app.modules.reports.allure_auth_cache import (
    AllureAuthGrant,
    invalidate_allure_auth_cache,
    read_cached_public_grant,
    write_cached_public_grant,
)
from app.modules.reports.models import AllureReportVersion, PublicReport, Report

__all__ = [
    "ALLURE_SECURITY_HEADERS",
    "AllureAuthGrant",
    "ResolvedAllureAsset",
    "authorize_project_allure_access",
    "authorize_public_allure_access",
    "build_allure_asset_response",
    "generate_gzip_sidecars",
    "invalidate_allure_auth_cache",
    "resolve_allure_asset_file",
]

ALLURE_SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'self' 'unsafe-inline' 'unsafe-eval' data: blob:; "
        "object-src 'none'; frame-ancestors 'self';"
    ),
}

_COMPRESSIBLE_SUFFIXES = frozenset({".html", ".js", ".css", ".json", ".xml", ".svg", ".txt", ".log"})
_EXPLICIT_MIME_MAP: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".xml": "application/xml; charset=utf-8",
    ".svg": "image/svg+xml",
    ".txt": "text/plain; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}
_UI_SHELL_EXACT = frozenset({"app.js", "styles.css", "favicon.ico"})
_UI_SHELL_FONT_SUFFIXES = frozenset({".woff", ".woff2", ".ttf", ".eot"})
_ENCODED_TRAVERSAL_RE = re.compile(r"(%00|%2e|%2f|%5c)", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class ResolvedAllureAsset:
    """经鉴权与规范路径校验后的 Allure 静态资源描述符。"""

    abs_path: Path
    rel_asset: str
    media_type: str
    is_offload_eligible: bool
    internal_redirect_uri: str | None
    cache_control: str
    etag: str | None
    last_modified: str | None
    mtime_epoch: float


def authorize_public_allure_access(
    db: Session,
    *,
    version_id: int,
    share_token: str,
) -> AllureAuthGrant:
    """公开 Allure 报告单次关联查询鉴权（可选失效安全 Redis 缓存，Redis 异常自动回退 DB）。"""
    cached = read_cached_public_grant(share_token, version_id)
    if cached is not None:
        return cached

    now = datetime.now(UTC)
    row = db.execute(
        select(
            AllureReportVersion.id,
            AllureReportVersion.project_id,
            AllureReportVersion.report_id,
            AllureReportVersion.source_type,
            AllureReportVersion.extracted_rel_dir,
            AllureReportVersion.entry_file,
            PublicReport.id.label("share_id"),
            PublicReport.expires_at,
        )
        .join(Report, Report.id == AllureReportVersion.report_id)
        .join(PublicReport, PublicReport.report_id == Report.id)
        .where(
            AllureReportVersion.id == version_id,
            AllureReportVersion.is_cleaned.is_(False),
            AllureReportVersion.project_id == Report.project_id,
            Report.deleted_at.is_(None),
            PublicReport.share_token == share_token,
            PublicReport.revoked_at.is_(None),
            PublicReport.expires_at > now,
        )
    ).first()
    if row is None:
        raise AppError(404, "PUBLIC_REPORT_INVALID", "公开报告分享链接无效、已过期或对应报告版本不存在")
    if row.source_type != "allure_static_bundle" or not row.extracted_rel_dir:
        raise AppError(400, "ALLURE_NOT_STATIC_BUNDLE", "该版本为原始 Allure Results，无可在线预览的静态 HTML 包")

    grant = AllureAuthGrant(
        version_id=int(row.id),
        project_id=int(row.project_id),
        report_id=int(row.report_id) if row.report_id is not None else None,
        extracted_rel_dir=str(row.extracted_rel_dir),
        entry_file=str(row.entry_file or "index.html"),
        expires_at_epoch=row.expires_at.timestamp(),
    )
    write_cached_public_grant(share_token, grant, share_id=int(row.share_id))
    return grant


def authorize_project_allure_access(
    db: Session,
    auth: AuthContext,
    *,
    project_id: int,
    version_id: int,
) -> AllureAuthGrant:
    """登录态项目成员访问 Allure 静态报告鉴权（强制校验项目隔离与报告未删除态）。"""
    require_project_role(db, auth, project_id, min_role="viewer")
    row = db.execute(
        select(
            AllureReportVersion.id,
            AllureReportVersion.project_id,
            AllureReportVersion.report_id,
            AllureReportVersion.source_type,
            AllureReportVersion.extracted_rel_dir,
            AllureReportVersion.entry_file,
        )
        .outerjoin(Report, Report.id == AllureReportVersion.report_id)
        .where(
            AllureReportVersion.id == version_id,
            AllureReportVersion.project_id == project_id,
            AllureReportVersion.is_cleaned.is_(False),
            or_(AllureReportVersion.report_id.is_(None), Report.deleted_at.is_(None)),
        )
    ).first()
    if row is None:
        raise AppError(404, "ALLURE_VERSION_NOT_FOUND", "Allure 报告版本不存在或已被清理")
    if row.source_type != "allure_static_bundle" or not row.extracted_rel_dir:
        raise AppError(400, "ALLURE_NOT_STATIC_BUNDLE", "该版本为原始 Allure Results，无可在线预览的静态 HTML 包")
    return AllureAuthGrant(
        version_id=int(row.id),
        project_id=int(row.project_id),
        report_id=int(row.report_id) if row.report_id is not None else None,
        extracted_rel_dir=str(row.extracted_rel_dir),
        entry_file=str(row.entry_file or "index.html"),
    )


def _is_revalidatable_ui_shell_asset(rel_asset: str) -> bool:
    """仅对不含业务测试结果的通用 Allure UI 壳资产开启需鉴权再验证缓存，敏感数据一律 no-store。"""
    normalized = rel_asset.strip("/")
    if normalized in _UI_SHELL_EXACT:
        return True
    if normalized.startswith("plugin/") and Path(normalized).suffix.lower() in {".js", ".css", ".svg", ".png"}:
        return True
    return Path(normalized).suffix.lower() in _UI_SHELL_FONT_SUFFIXES


def _guess_allure_mime(target: Path) -> str:
    suffix = target.suffix.lower()
    if suffix in _EXPLICIT_MIME_MAP:
        return _EXPLICIT_MIME_MAP[suffix]
    mime, _ = mimetypes.guess_type(str(target))
    return mime or "application/octet-stream"


def resolve_allure_asset_file(grant: AllureAuthGrant, asset_path: str = "") -> ResolvedAllureAsset:
    """基于已鉴权目录执行规范路径边界校验、符号链接防逃逸，并构造安全内部卸载 URI。"""
    raw_asset = asset_path or ""
    if (
        "\x00" in raw_asset
        or "\\" in raw_asset
        or "\r" in raw_asset
        or "\n" in raw_asset
        or _ENCODED_TRAVERSAL_RE.search(raw_asset)
    ):
        raise AppError(400, "UNSAFE_ASSET_PATH", "非法静态资源路径")

    rel_asset = raw_asset.strip("/") or grant.entry_file
    rel_parts = Path(rel_asset).parts
    if not rel_parts or Path(rel_asset).is_absolute() or ".." in rel_parts:
        raise AppError(400, "UNSAFE_ASSET_PATH", "非法静态资源路径")

    try:
        base_dir, is_dedicated = resolve_allure_bundle_dir(grant.extracted_rel_dir)
    except ValueError as exc:
        raise AppError(404, "ALLURE_VERSION_NOT_FOUND", "Allure 报告目录无效") from exc

    cur = base_dir
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink() and not cur.resolve().is_relative_to(base_dir):
            raise AppError(403, "SYMLINK_ESCAPE_BLOCKED", "检测到非法符号链接逃逸")

    target = (base_dir / rel_asset).resolve()
    if not target.is_relative_to(base_dir) or not target.exists() or not target.is_file():
        raise AppError(404, "ALLURE_ASSET_NOT_FOUND", "Allure 静态报告资源不存在")

    stat_res = target.stat()
    media_type = _guess_allure_mime(target)
    revalidatable = _is_revalidatable_ui_shell_asset(rel_asset)
    cache_control = "private, no-cache, must-revalidate" if revalidatable else "private, no-store"
    # 与 Nginx 原生 ETag 格式（秒级 mtime-hex + 文件字节数-hex）保持一致，确保卸载/回退双路径条件协商一致
    etag = f'"{int(stat_res.st_mtime):x}-{stat_res.st_size:x}"' if revalidatable else None
    last_modified = formatdate(stat_res.st_mtime, usegmt=True) if revalidatable else None

    internal_uri: str | None = None
    if is_dedicated:
        report_root = get_allure_reports_root()
        if target.is_relative_to(report_root):
            rel_under_root = target.relative_to(report_root).as_posix()
            prefix = (settings.ALLURE_INTERNAL_REDIRECT_PREFIX or "/_internal_allure").rstrip("/")
            internal_uri = f"{prefix}/{quote(rel_under_root, safe='/')}"

    return ResolvedAllureAsset(
        abs_path=target,
        rel_asset=rel_asset,
        media_type=media_type,
        is_offload_eligible=bool(is_dedicated and internal_uri),
        internal_redirect_uri=internal_uri,
        cache_control=cache_control,
        etag=etag,
        last_modified=last_modified,
        mtime_epoch=stat_res.st_mtime,
    )


def _accepted_etags(asset: ResolvedAllureAsset) -> set[str]:
    """返回合法匹配 ETag 集合（同时兼容原文文件与 gzip_static .gz 伴生文件 ETag）。"""
    if not asset.etag:
        return set()
    tags = {asset.etag}
    gz_path = asset.abs_path.with_name(asset.abs_path.name + ".gz")
    if gz_path.is_file():
        gz_stat = gz_path.stat()
        tags.add(f'"{int(gz_stat.st_mtime):x}-{gz_stat.st_size:x}"')
    return tags


def _is_not_modified(request: Request, asset: ResolvedAllureAsset) -> bool:
    """在鉴权完成后校验条件请求头（If-None-Match / If-Modified-Since）。"""
    if not asset.etag:
        return False
    inm = request.headers.get("if-none-match")
    if inm:
        if inm.strip() == "*":
            return True
        valid_tags = _accepted_etags(asset)
        candidates = [tag.strip().removeprefix("W/").strip() for tag in inm.split(",")]
        return any(c in valid_tags for c in candidates)
    ims = request.headers.get("if-modified-since")
    if ims:
        try:
            ims_dt = parsedate_to_datetime(ims)
            if ims_dt.tzinfo is None:
                ims_dt = ims_dt.replace(tzinfo=UTC)
            return int(asset.mtime_epoch) <= int(ims_dt.timestamp())
        except (TypeError, ValueError):
            return False
    return False


def build_allure_asset_response(asset: ResolvedAllureAsset, request: Request) -> Response:
    """构造最终静态响应：鉴权后支持 304、受控 Nginx X-Accel-Redirect 卸载或 FastAPI FileResponse 回退。"""
    headers = {
        **ALLURE_SECURITY_HEADERS,
        "Cache-Control": asset.cache_control,
    }
    if asset.etag:
        headers["ETag"] = asset.etag
    if asset.last_modified:
        headers["Last-Modified"] = asset.last_modified

    if _is_not_modified(request, asset):
        return Response(status_code=304, headers=headers)

    if settings.ALLURE_STATIC_OFFLOAD_ENABLED and asset.is_offload_eligible and asset.internal_redirect_uri:
        headers["X-Accel-Redirect"] = asset.internal_redirect_uri
        return Response(status_code=200, media_type=asset.media_type, headers=headers)

    return FileResponse(path=asset.abs_path, media_type=asset.media_type, headers=headers)


def generate_gzip_sidecars(bundle_dir: Path, *, min_bytes: int = 1024, level: int = 5) -> int:
    """在不可变报告发布前原子生成 .gz 伴生文件（保持原文件 mtime，仅对可压缩文本生效）。"""
    if not settings.ALLURE_PRECOMPRESS_GZIP_SIDECARS:
        return 0
    created = 0
    resolved_root = bundle_dir.resolve()
    for path in sorted(resolved_root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        if path.suffix.lower() not in _COMPRESSIBLE_SUFFIXES:
            continue
        st = path.stat()
        if st.st_size < min_bytes:
            continue
        raw = path.read_bytes()
        compressed = gzip.compress(raw, compresslevel=level)
        if len(compressed) >= st.st_size:
            continue
        gz_path = path.with_name(path.name + ".gz")
        tmp_path = path.with_name(f".{path.name}.gz.staging")
        tmp_path.write_bytes(compressed)
        os.utime(tmp_path, (st.st_atime, st.st_mtime))
        tmp_path.replace(gz_path)
        created += 1
    return created
