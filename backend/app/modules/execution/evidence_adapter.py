"""统一测试执行证据信封与专业执行器结果适配契约（C0 / C3）。

位于 execution 共享协议层，供用例直接运行、手工登记、Web UI、本地流水线、安全扫描与代码自动化结果导入统一复用，
避免跨业务模块循环依赖，并保障所有结果携带可解释、版本可追溯、不事后篡改的证据元数据。
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

EVIDENCE_SCHEMA_VERSION = "evidence-v1"

# 合法覆盖角色与证据作用域常量
COVERAGE_ROLES = frozenset({"full", "partial", "unknown"})
EVIDENCE_SCOPES = frozenset({
    "full_case",
    "partial_binding",
    "manual_steps",
    "web_ui_case",
    "infrastructure_pipeline",
    "code_test",
    "security_scan_check",
    "historical",
})


def build_evidence_envelope(
    *,
    project_id: int,
    run_id: int,
    case_key: str = "",
    case_version: int | None = None,
    binding_id: int | None = None,
    binding_version: int | None = None,
    asset_type: str | None = None,
    asset_id: int | None = None,
    asset_revision: str = "",
    coverage_role: str = "unknown",
    is_required: bool = False,
    environment_id: int | None = None,
    test_identity: str = "",
    attempt_no: int = 1,
    is_final: bool = True,
    executed_at: str | None = None,
    provenance: str = "direct",
    evidence_scope: str = "full_case",
    manifest_digest: str = "",
    reconciliation_conflict: bool = False,
    artifact_ids: list[int] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造标准版本化证据信封（绝不含明文凭据、Token 或原始存储路径）。"""
    role = coverage_role if coverage_role in COVERAGE_ROLES else "unknown"
    scope = evidence_scope if evidence_scope in EVIDENCE_SCOPES else "historical"
    envelope: dict[str, Any] = {
        "schema_version": EVIDENCE_SCHEMA_VERSION,
        "project_id": project_id,
        "run_id": run_id,
        "case_key": case_key,
        "case_version": case_version,
        "binding_id": binding_id,
        "binding_version": binding_version,
        "asset_type": asset_type,
        "asset_id": asset_id,
        "asset_revision": asset_revision,
        "coverage_role": role,
        "is_required": bool(is_required),
        "environment_id": environment_id,
        "test_identity": test_identity,
        "attempt_no": max(1, int(attempt_no)),
        "is_final": bool(is_final),
        "executed_at": executed_at or datetime.now(UTC).isoformat(),
        "provenance": provenance,
        "evidence_scope": scope,
        "manifest_digest": manifest_digest,
        "reconciliation_conflict": bool(reconciliation_conflict),
        "artifact_ids": [int(a) for a in (artifact_ids or [])],
    }
    if extra:
        envelope["extra"] = extra
    return envelope


def attach_evidence_envelope(metrics_json: dict[str, Any] | None, envelope: dict[str, Any]) -> dict[str, Any]:
    """将标准证据信封合入 TestResult.metrics_json，保留已有扩展字段便于向后兼容。"""
    base = dict(metrics_json or {})
    base["evidence"] = envelope
    # 顶层同步关键只读索引字段，兼容既有查询与前端展示
    if envelope.get("case_key"):
        base.setdefault("case_key", envelope["case_key"])
    if envelope.get("case_version") is not None:
        base["case_version"] = envelope["case_version"]
    if envelope.get("binding_id") is not None:
        base["link_id"] = envelope["binding_id"]
        base["binding_version"] = envelope.get("binding_version")
    if envelope.get("asset_type"):
        base["asset_type"] = envelope["asset_type"]
    if envelope.get("asset_id") is not None:
        base["asset_id"] = envelope["asset_id"]
    if envelope.get("asset_revision"):
        base["asset_revision"] = envelope["asset_revision"]
    base["coverage_role"] = envelope["coverage_role"]
    base["is_required"] = envelope["is_required"]
    base["evidence_scope"] = envelope["evidence_scope"]
    return base


def _infer_legacy_provenance(
    metrics: dict[str, Any], *, run_type: str, automation_test_id: int | None
) -> tuple[str, str, str, bool, str | None, int | None]:
    mode = str(metrics.get("mode") or "")
    case_version = metrics.get("case_version")
    asset_type = metrics.get("asset_type")
    asset_id = metrics.get("asset_id")
    if mode == "manual" and case_version is not None:
        return "full", "manual", "manual_steps", False, asset_type, asset_id
    if automation_test_id is not None:
        role = str(metrics.get("coverage_role") or "unknown")
        return role, "code_automation", "code_test", False, asset_type or "automation_test", asset_id or automation_test_id
    if run_type == "web":
        role = str(metrics.get("coverage_role") or "unknown")
        return role, "web_ui", "web_ui_case", role == "unknown", asset_type, asset_id
    if run_type == "security":
        return "partial", "security_scan", "security_scan_check", False, asset_type, asset_id
    raw_role = str(metrics.get("coverage_role") or "unknown")
    role = raw_role if raw_role in COVERAGE_ROLES else "unknown"
    return role, "historical", "historical", role == "unknown" or case_version is None, asset_type, asset_id


def extract_evidence_envelope(
    metrics_json: dict[str, Any] | None,
    *,
    project_id: int,
    run_id: int,
    run_type: str = "",
    environment_id: int | None = None,
    attempt_no: int = 1,
    is_final: bool = True,
    executed_at: str = "",
    automation_test_id: int | None = None,
) -> dict[str, Any]:
    """从 TestResult.metrics_json 解析证据信封；缺失信封的历史记录标注 historical/unknown，绝不自动提升为 full。"""
    metrics = metrics_json if isinstance(metrics_json, dict) else {}
    raw = metrics.get("evidence")
    if isinstance(raw, dict) and raw.get("schema_version"):
        out = dict(raw)
        out.setdefault("project_id", project_id)
        out.setdefault("run_id", run_id)
        out.setdefault("environment_id", environment_id)
        out.setdefault("attempt_no", attempt_no)
        out.setdefault("is_final", is_final)
        out.setdefault("executed_at", executed_at)
        out.setdefault("historical_unverified", out.get("coverage_role") == "unknown")
        return out

    role, provenance, scope, historical_unverified, asset_type, asset_id = _infer_legacy_provenance(
        metrics, run_type=run_type, automation_test_id=automation_test_id
    )
    case_version = metrics.get("case_version")
    link_id = metrics.get("link_id")
    env = build_evidence_envelope(
        project_id=project_id,
        run_id=run_id,
        case_key=str(metrics.get("case_key") or ""),
        case_version=int(case_version) if isinstance(case_version, int) else None,
        binding_id=int(link_id) if isinstance(link_id, int) else None,
        binding_version=metrics.get("binding_version"),
        asset_type=str(asset_type) if asset_type else None,
        asset_id=int(asset_id) if isinstance(asset_id, int) else None,
        asset_revision=str(metrics.get("asset_revision") or ""),
        coverage_role=role,
        is_required=bool(metrics.get("is_required", False)),
        environment_id=environment_id,
        test_identity=str(metrics.get("canonical_key") or metrics.get("test_identity") or ""),
        attempt_no=attempt_no,
        is_final=is_final,
        executed_at=executed_at,
        provenance=provenance,
        evidence_scope=scope,
        manifest_digest=str(metrics.get("manifest_digest") or ""),
        reconciliation_conflict=bool(metrics.get("reconciliation_conflict", False)),
    )
    env["historical_unverified"] = historical_unverified
    return env
