"""公共底座增强能力与并行开发契约回归测试。

验证范围：
- 审计敏感信息递归脱敏（redaction）；
- 组织与项目软删除及回收站恢复闭环；
- 受控产物存储 Path.is_relative_to 防路径穿越（含同前缀目录逃逸）；
- 事务边界 transaction_scope 异常回滚；
- 本地 Runner 取消令牌 TaskCancellationToken；
- 违禁能力（AI 评测、外部 CI）已彻底移除。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.contracts import TaskCancellationToken
from app.core.database import SessionLocal, transaction_scope
from app.core.redaction import MASK_PLACEHOLDER, redact_sensitive_data
from app.core.storage import (
    delete_artifact_file,
    read_artifact_bytes,
    resolve_artifact_path,
    save_artifact_bytes,
)
from app.modules.system.models import AuditLog
from app.modules.system.service import record_audit
from tests.conftest import create_admin_and_login, register_and_login


def test_audit_redaction_masks_nested_secrets() -> None:
    """审计日志写入时自动递归遮蔽嵌套敏感字段。"""
    payload = {
        "username": "alice",
        "password": "PlainPassword123!",
        "nested": {
            "api_key": "sk-secret-key",
            "headers": {"Authorization": "Bearer secret-jwt", "X-Safe": "ok"},
        },
        "items": [{"token": "atp_secret"}],
    }
    redacted = redact_sensitive_data(payload)
    assert redacted["username"] == "alice"
    assert redacted["password"] == MASK_PLACEHOLDER
    assert redacted["nested"]["api_key"] == MASK_PLACEHOLDER
    assert redacted["nested"]["headers"]["Authorization"] == MASK_PLACEHOLDER
    assert redacted["nested"]["headers"]["X-Safe"] == "ok"
    assert redacted["items"][0]["token"] == MASK_PLACEHOLDER

    with SessionLocal() as db:
        log = record_audit(
            db,
            action="test.redaction",
            resource_type="secret_check",
            resource_id="1",
            summary="脱敏测试",
            detail=payload,
        )
        db.commit()
        saved = db.get(AuditLog, log.id)
        assert saved is not None and saved.detail is not None
        assert saved.detail["password"] == MASK_PLACEHOLDER


def test_soft_delete_and_restore_for_org_and_project(client: TestClient) -> None:
    """组织与项目软删除后不可见，通过恢复接口可完整还原。"""
    _, tok = create_admin_and_login(client, "softdel_owner", "softdel@example.com")
    h = {"Authorization": f"Bearer {tok}"}

    org = client.post("/api/v1/organizations", headers=h, json={"name": "软删组织", "slug": "softdel-org"}).json()
    org_id = org["id"]
    proj = client.post(
        "/api/v1/projects",
        headers=h,
        json={"organization_id": org_id, "name": "软删项目", "key": "SOFTDEL"},
    ).json()
    proj_id = proj["id"]

    # 软删除项目 -> 404 -> 回收站恢复 -> 200
    assert client.delete(f"/api/v1/projects/{proj_id}", headers=h).status_code == 204
    assert client.get(f"/api/v1/projects/{proj_id}", headers=h).status_code == 404
    restored_proj = client.post(f"/api/v1/projects/{proj_id}/undelete", headers=h)
    assert restored_proj.status_code == 200 and restored_proj.json()["id"] == proj_id
    assert client.get(f"/api/v1/projects/{proj_id}", headers=h).status_code == 200

    # 软删除组织 -> 404 -> 回收站恢复 -> 200
    assert client.delete(f"/api/v1/organizations/{org_id}", headers=h).status_code == 204
    assert client.get(f"/api/v1/organizations/{org_id}", headers=h).status_code == 404
    restored_org = client.post(f"/api/v1/organizations/{org_id}/restore", headers=h)
    assert restored_org.status_code == 200 and restored_org.json()["id"] == org_id
    assert client.get(f"/api/v1/organizations/{org_id}", headers=h).status_code == 200


def test_artifact_storage_blocks_traversal_and_supports_lifecycle(tmp_path, monkeypatch) -> None:
    """受控产物存储阻止路径穿越与同前缀目录逃逸，并支持写入/读取/删除。"""
    monkeypatch.setenv("ARTIFACT_STORAGE_DIR", str(tmp_path / "artifacts"))
    rel_path, size, digest = save_artifact_bytes(
        project_id=7,
        category="logs",
        filename="run.log",
        content=b"hello-artifact",
    )
    assert size == 14 and len(digest) == 64
    assert read_artifact_bytes(rel_path) == b"hello-artifact"
    assert delete_artifact_file(rel_path) is True
    assert delete_artifact_file(rel_path) is False

    with pytest.raises(ValueError):
        resolve_artifact_path("../artifacts_evil/secret.txt")
    with pytest.raises(ValueError):
        resolve_artifact_path("/etc/passwd")


def test_transaction_scope_rollback_and_cancellation_token() -> None:
    """transaction_scope 异常时自动回滚；TaskCancellationToken 正确传递取消状态。"""
    token = TaskCancellationToken()
    assert token.is_cancelled is False
    token.cancel("超时终止")
    assert token.is_cancelled is True
    assert token.reason == "超时终止"

    with SessionLocal() as db:
        with pytest.raises(RuntimeError):
            with transaction_scope(db):
                record_audit(db, action="tx.rollback", resource_type="tx", resource_id="99", summary="应回滚")
                db.flush()
                raise RuntimeError("boom")
        found = db.query(AuditLog).filter(AuditLog.action == "tx.rollback").all()
        assert found == []


def test_forbidden_ai_evaluation_routes_removed(client: TestClient) -> None:
    """AI/ASR/FunASR 评测接口已从路由彻底移除。"""
    _, tok = register_and_login(client, "check_user", "check_user@example.com")
    h = {"Authorization": f"Bearer {tok}"}
    assert client.get("/api/v1/projects/1/ai-eval/datasets", headers=h).status_code == 404
    assert client.get("/api/v1/projects/1/ai-eval/funasr-experiments", headers=h).status_code == 404
