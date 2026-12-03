"""Allure 报告单次关联鉴权、可失效 Redis 缓存、X-Accel-Redirect 卸载、安全负向与日志脱敏验收测试。"""
from __future__ import annotations

import io
import json
import logging
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.core.logging import RequestIdFilter
from app.core.redaction import MASK_PLACEHOLDER, redact_request_path
from app.core.storage import get_allure_reports_root, get_storage_root
from app.modules.reports import allure_auth_cache
from app.modules.reports.models import AllureReportVersion, PublicReport, Report
from tests.conftest import ensure_admin_headers, register_and_login


class _FakeRedis:
    """支持模拟正常缓存、跨进程失效与 Redis 宕机故障的受控内存桩。"""

    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.sets: dict[str, set[str]] = {}
        self.down = False

    def get(self, key: str):
        if self.down:
            raise ConnectionError("redis down")
        return self.kv.get(key)

    def smembers(self, key: str):
        if self.down:
            raise ConnectionError("redis down")
        return set(self.sets.get(key, set()))

    def delete(self, *keys: str):
        if self.down:
            raise ConnectionError("redis down")
        for k in keys:
            self.kv.pop(k, None)
            self.sets.pop(k, None)

    def pipeline(self, transaction: bool = False):
        parent = self

        class _Pipe:
            def setex(self, k, _ttl, v):
                parent.kv[k] = v

            def sadd(self, k, v):
                parent.sets.setdefault(k, set()).add(v)

            def expire(self, _k, _ttl):
                return None

            def execute(self):
                if parent.down:
                    raise ConnectionError("redis down")
                return []

        return _Pipe()


def _setup_project(
    client: TestClient, username: str, email: str, org_slug: str, proj_key: str
) -> tuple[int, dict[str, str], int]:
    uid, tok = register_and_login(client, username, email)
    headers = {"Authorization": f"Bearer {tok}"}
    h_admin = ensure_admin_headers(client)
    org_id = client.post(
        "/api/v1/organizations", headers=h_admin, json={"name": f"组织-{proj_key}", "slug": org_slug}
    ).json()["id"]
    pid = client.post(
        "/api/v1/projects",
        headers=h_admin,
        json={"organization_id": org_id, "name": f"项目-{proj_key}", "key": proj_key},
    ).json()["id"]
    client.post(f"/api/v1/organizations/{org_id}/members", headers=h_admin, json={"user_id": uid, "role": "member"})
    client.post(f"/api/v1/projects/{pid}/members", headers=h_admin, json={"user_id": uid, "role": "owner"})
    return uid, headers, pid


def _make_static_bundle_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("index.html", b"<!doctype html><html><body>Allure Report Root</body></html>")
        zf.writestr("app.js", ("console.log('allure-ui-shell');\n" * 80).encode("utf-8"))
        zf.writestr("styles.css", ("body { color: #222; }\n" * 80).encode("utf-8"))
        zf.writestr("widgets/summary.json", json.dumps({"statistic": {"total": 3, "passed": 2, "failed": 1}}).encode())
        zf.writestr("data/attachments/trace.log", ("diagnostic line\n" * 120).encode("utf-8"))
    return buf.getvalue()


def _seed_shared_allure(
    client: TestClient, headers: dict[str, str], pid: int, title: str
) -> tuple[int, int, int, str]:
    with SessionLocal() as db:
        rep = Report(project_id=pid, report_type="local_pipeline", title=title, summary_json={"total": 3})
        db.add(rep)
        db.commit()
        db.refresh(rep)
        rep_id = rep.id

    ver_resp = client.post(
        f"/api/v1/projects/{pid}/allure-reports/upload",
        headers=headers,
        files={"file": ("allure-bundle.zip", _make_static_bundle_zip(), "application/zip")},
        data={"source_type": "allure_static_bundle", "report_id": str(rep_id)},
    )
    assert ver_resp.status_code == 201, ver_resp.text
    ver_id = ver_resp.json()["id"]

    share_resp = client.post(
        f"/api/v1/projects/{pid}/reports/{rep_id}/share",
        headers=headers,
        json={"expires_hours": 12},
    )
    assert share_resp.status_code == 201, share_resp.text
    share_data = share_resp.json()
    return rep_id, ver_id, share_data["id"], share_data["share_token"]


def test_joined_single_query_offload_fallback_headers_head_range_and_gz_sidecars(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """验证单次关联 SQL、X-Accel-Redirect 与 FileResponse 双路径、HEAD/Range、安全头与 .gz 预压缩。"""
    monkeypatch.setenv("ARTIFACT_STORAGE_DIR", str(tmp_path / "storage"))
    monkeypatch.setenv("ALLURE_REPORT_ROOT", str(tmp_path / "allure_only"))
    monkeypatch.setattr(settings, "ALLURE_AUTH_CACHE_ENABLED", False)
    monkeypatch.setattr(settings, "ALLURE_PRECOMPRESS_GZIP_SIDECARS", True)

    _, headers, pid = _setup_project(client, "alr_offload", "alr_offload@example.com", "alr-off-org", "ALROFF")
    _rep_id, ver_id, _share_id, token = _seed_shared_allure(client, headers, pid, "卸载与单查询验证")

    with SessionLocal() as db:
        ver = db.get(AllureReportVersion, ver_id)
        assert ver is not None
        assert ver.extracted_rel_dir.startswith("allure_reports/")
        sub_dir = get_allure_reports_root() / ver.extracted_rel_dir.removeprefix("allure_reports/")
        assert (sub_dir / "app.js.gz").is_file()
        assert (sub_dir / "styles.css.gz").is_file()
        assert (sub_dir / "data" / "attachments" / "trace.log.gz").is_file()

    sql_statements: list[str] = []

    def _count_sql(_conn, _cursor, statement, _params, _ctx, _many):
        sql_statements.append(statement)

    monkeypatch.setattr(settings, "ALLURE_STATIC_OFFLOAD_ENABLED", True)
    event.listen(engine, "before_cursor_execute", _count_sql)
    try:
        offload_resp = client.get(f"/api/v1/public/reports/{token}/allure/{ver_id}/view/app.js")
    finally:
        event.remove(engine, "before_cursor_execute", _count_sql)

    assert offload_resp.status_code == 200
    assert len(sql_statements) == 1
    assert offload_resp.headers.get("x-accel-redirect", "").startswith("/_internal_allure/project_")
    assert offload_resp.headers.get("x-content-type-options") == "nosniff"
    assert offload_resp.headers.get("referrer-policy") == "no-referrer"
    assert "object-src 'none'" in (offload_resp.headers.get("content-security-policy") or "")
    assert offload_resp.headers.get("cache-control") == "private, no-cache, must-revalidate"
    etag = offload_resp.headers.get("etag")
    assert etag

    idx_resp = client.get(f"/api/v1/public/reports/{token}/allure/{ver_id}/view/index.html")
    assert idx_resp.status_code == 200
    assert idx_resp.headers.get("cache-control") == "private, no-store"
    assert "etag" not in idx_resp.headers

    reval_304 = client.get(
        f"/api/v1/public/reports/{token}/allure/{ver_id}/view/app.js",
        headers={"If-None-Match": etag},
    )
    assert reval_304.status_code == 304
    assert "x-accel-redirect" not in reval_304.headers

    monkeypatch.setattr(settings, "ALLURE_STATIC_OFFLOAD_ENABLED", False)
    fb_get = client.get(f"/api/v1/public/reports/{token}/allure/{ver_id}/view/app.js")
    assert fb_get.status_code == 200
    assert "x-accel-redirect" not in fb_get.headers
    assert b"allure-ui-shell" in fb_get.content

    fb_head = client.head(f"/api/v1/public/reports/{token}/allure/{ver_id}/view/app.js")
    assert fb_head.status_code == 200 and fb_head.content == b""

    fb_range = client.get(
        f"/api/v1/public/reports/{token}/allure/{ver_id}/view/data/attachments/trace.log",
        headers={"Range": "bytes=0-15"},
    )
    assert fb_range.status_code == 206 and len(fb_range.content) == 16


def test_negative_security_path_symlink_and_cross_project(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """验证错版本、跨项目、编码路径穿越与符号链接逃逸全部 fail-closed 且不输出 X-Accel-Redirect。"""
    monkeypatch.setenv("ARTIFACT_STORAGE_DIR", str(tmp_path / "storage"))
    monkeypatch.setenv("ALLURE_REPORT_ROOT", str(tmp_path / "allure_only"))
    monkeypatch.setattr(settings, "ALLURE_STATIC_OFFLOAD_ENABLED", True)
    monkeypatch.setattr(settings, "ALLURE_AUTH_CACHE_ENABLED", False)

    _, h1, pid1 = _setup_project(client, "alr_sec1", "alr_sec1@example.com", "alr-sec1-org", "ALRSEC1")
    _, h2, pid2 = _setup_project(client, "alr_sec2", "alr_sec2@example.com", "alr-sec2-org", "ALRSEC2")

    _rep1, ver1, _sh1, tok1 = _seed_shared_allure(client, h1, pid1, "报告一")
    _rep2, ver2, _sh2, _tok2 = _seed_shared_allure(client, h2, pid2, "报告二")

    wrong_ver = client.get(f"/api/v1/public/reports/{tok1}/allure/{ver2}/view/index.html")
    assert wrong_ver.status_code == 404 and "x-accel-redirect" not in wrong_ver.headers
    cross_proj = client.get(f"/api/v1/projects/{pid2}/allure-reports/{ver1}/view/index.html", headers=h2)
    assert cross_proj.status_code == 404 and "x-accel-redirect" not in cross_proj.headers

    for bad_path in ("..%2F..%2Fetc%2Fpasswd", "%2e%2e/secret.txt", "a\\..\\b"):
        r_bad = client.get(f"/api/v1/public/reports/{tok1}/allure/{ver1}/view/{bad_path}")
        assert r_bad.status_code in {400, 404} and "x-accel-redirect" not in r_bad.headers

    secret_outside = tmp_path / "outside_secret.txt"
    secret_outside.write_text("TOP_SECRET_DATA", encoding="utf-8")
    with SessionLocal() as db:
        v_obj = db.get(AllureReportVersion, ver1)
        assert v_obj is not None
        bundle_dir = get_allure_reports_root() / v_obj.extracted_rel_dir.removeprefix("allure_reports/")
        (bundle_dir / "escape.txt").symlink_to(secret_outside)

    r_sym = client.get(f"/api/v1/public/reports/{tok1}/allure/{ver1}/view/escape.txt")
    assert r_sym.status_code == 403 and "x-accel-redirect" not in r_sym.headers


def test_redis_cache_invalidation_outage_revocation_and_legacy_fallback(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """验证 Redis 正向缓存零 SQL、陈旧缓存拦截、吊销后条件请求拒绝 304、Redis 宕机降级与历史目录回退。"""
    monkeypatch.setenv("ARTIFACT_STORAGE_DIR", str(tmp_path / "storage"))
    monkeypatch.setenv("ALLURE_REPORT_ROOT", str(tmp_path / "allure_only"))
    monkeypatch.setattr(settings, "ALLURE_STATIC_OFFLOAD_ENABLED", True)
    monkeypatch.setattr(settings, "ALLURE_AUTH_CACHE_ENABLED", True)
    monkeypatch.setattr(settings, "ALLURE_AUTH_CACHE_TTL_SECONDS", 45)

    fake_redis = _FakeRedis()
    monkeypatch.setattr(allure_auth_cache, "_get_redis_client", lambda: fake_redis)

    _, h1, pid1 = _setup_project(client, "alr_cac", "alr_cac@example.com", "alr-cac-org", "ALRCAC")
    rep1, ver1, share1_id, tok1 = _seed_shared_allure(client, h1, pid1, "缓存与吊销报告")

    warm_resp = client.get(f"/api/v1/public/reports/{tok1}/allure/{ver1}/view/app.js")
    assert warm_resp.status_code == 200
    cached_etag = warm_resp.headers["etag"]

    cached_sql: list[str] = []

    def _count_cached(_conn, _cursor, statement, _params, _ctx, _many):
        cached_sql.append(statement)

    event.listen(engine, "before_cursor_execute", _count_cached)
    try:
        hit_resp = client.get(f"/api/v1/public/reports/{tok1}/allure/{ver1}/view/app.js")
    finally:
        event.remove(engine, "before_cursor_execute", _count_cached)
    assert hit_resp.status_code == 200 and len(cached_sql) == 0

    cache_key = allure_auth_cache.auth_cache_key(tok1, ver1)
    stale_payload = json.loads(fake_redis.kv[cache_key])
    stale_payload["expires_at_epoch"] = (datetime.now(UTC) - timedelta(seconds=10)).timestamp()
    fake_redis.kv[cache_key] = json.dumps(stale_payload)
    assert client.get(f"/api/v1/public/reports/{tok1}/allure/{ver1}/view/app.js").status_code == 200

    assert client.post(f"/api/v1/projects/{pid1}/report-shares/{share1_id}/revoke", headers=h1).status_code == 204
    after_revoke = client.get(
        f"/api/v1/public/reports/{tok1}/allure/{ver1}/view/app.js",
        headers={"If-None-Match": cached_etag},
    )
    assert after_revoke.status_code == 404 and "x-accel-redirect" not in after_revoke.headers

    sh_new = client.post(f"/api/v1/projects/{pid1}/reports/{rep1}/share", headers=h1, json={"expires_hours": 6}).json()
    tok_new = sh_new["share_token"]
    fake_redis.down = True
    assert client.get(f"/api/v1/public/reports/{tok_new}/allure/{ver1}/view/index.html").status_code == 200
    assert client.get(f"/api/v1/public/reports/{tok1}/allure/{ver1}/view/index.html").status_code == 404
    fake_redis.down = False

    assert client.delete(f"/api/v1/projects/{pid1}/reports/{rep1}", headers=h1).status_code == 204
    assert client.get(f"/api/v1/public/reports/{tok_new}/allure/{ver1}/view/index.html").status_code == 404

    with SessionLocal() as db:
        rep_row = db.get(Report, rep1)
        assert rep_row is not None
        rep_row.deleted_at = None
        pub_row = db.get(PublicReport, sh_new["id"])
        assert pub_row is not None
        pub_row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        db.commit()
    allure_auth_cache.invalidate_allure_auth_cache(share_id=sh_new["id"], report_id=rep1)
    assert client.get(f"/api/v1/public/reports/{tok_new}/allure/{ver1}/view/index.html").status_code == 404

    legacy_dir = get_storage_root() / f"project_{pid1}" / "allure_extracted" / "legacy_hist"
    legacy_dir.mkdir(parents=True, exist_ok=True)
    (legacy_dir / "index.html").write_text("<html>legacy allure report</html>", encoding="utf-8")
    with SessionLocal() as db:
        pub_row = db.get(PublicReport, sh_new["id"])
        assert pub_row is not None
        pub_row.expires_at = datetime.now(UTC) + timedelta(hours=2)
        legacy_ver = AllureReportVersion(
            project_id=pid1,
            report_id=rep1,
            version_no=99,
            source_type="allure_static_bundle",
            extracted_rel_dir=f"project_{pid1}/allure_extracted/legacy_hist",
            entry_file="index.html",
            summary_json={},
            size_bytes=32,
        )
        db.add(legacy_ver)
        db.commit()
        legacy_vid = legacy_ver.id

    leg_resp = client.get(f"/api/v1/public/reports/{tok_new}/allure/{legacy_vid}/view/index.html")
    assert leg_resp.status_code == 200
    assert "x-accel-redirect" not in leg_resp.headers
    assert b"legacy allure report" in leg_resp.content


def test_public_report_token_redacted_from_application_logs(client: TestClient) -> None:
    """验证请求日志中间件与 Uvicorn 日志过滤器均绝不记录明文公开报告分享令牌。"""
    secret_tok = "SecretShareToken_AbCdEf1234567890"
    redacted = redact_request_path(f"/api/v1/public/reports/{secret_tok}/allure/42/view/index.html")
    assert secret_tok not in redacted
    assert MASK_PLACEHOLDER in redacted
    assert "/allure/42/view/index.html" in redacted

    # 验证日志过滤器同时脱敏 uvicorn.access 风格 args 参数
    rec = logging.LogRecord(
        name="uvicorn.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='%s - "%s %s HTTP/%s" %d',
        args=("127.0.0.1:1234", "GET", f"/api/v1/public/reports/{secret_tok}/allure/42/view/app.js", "1.1", 200),
        exc_info=None,
    )
    assert RequestIdFilter().filter(rec) is True
    rendered = rec.getMessage()
    assert secret_tok not in rendered and MASK_PLACEHOLDER in rendered

    captured: list[str] = []

    class _CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(record.getMessage())

    handler = _CaptureHandler()
    root_logger = logging.getLogger()
    app_logger = logging.getLogger("app.main")
    prev_disabled = app_logger.disabled
    app_logger.disabled = False
    root_logger.addHandler(handler)
    try:
        resp = client.get(f"/api/v1/public/reports/{secret_tok}/allure/42/view/index.html")
    finally:
        root_logger.removeHandler(handler)
        app_logger.disabled = prev_disabled

    assert resp.status_code == 404
    combined_logs = "\n".join(captured)
    assert secret_tok not in combined_logs
    assert MASK_PLACEHOLDER in combined_logs
