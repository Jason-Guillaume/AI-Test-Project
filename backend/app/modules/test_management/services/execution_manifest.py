"""不可变执行意图清单、公开脱敏投影与受限可执行快照编排器（D0 / D1 / C1）。"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import compute_keyed_digest
from app.core.redaction import collect_potential_secrets, redact_sensitive_data
from app.modules.api_testing.models import ApiDefinition
from app.modules.test_management.models import BusinessScenario, TestCase
from app.modules.test_management.schemas.execution import CaseRunTargetOut
from app.modules.test_management.services.execution_snapshot_builder import (
    collect_scenario_api_ids,
    compute_credential_version_fingerprint,
    compute_environment_config_revision,
    resolve_credential_refs,
    resolve_environment_bundle,
    snapshot_api_pair,
    snapshot_scenario_pair,
)

__all__ = [
    "MANIFEST_SCHEMA_VERSION",
    "build_execution_manifest",
    "canonical_digest",
    "compute_credential_version_fingerprint",
    "compute_environment_config_revision",
    "normalize_step_snapshot",
    "resolve_environment_bundle",
    "resolve_environment_snapshot",
]

MANIFEST_SCHEMA_VERSION = "manifest-v2"
_SAFE_HTTP_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def canonical_digest(payload: Any) -> str:
    """计算非敏感公开元数据的确定性 SHA-256 摘要。"""
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def normalize_step_snapshot(raw_steps: list[Any] | None) -> list[dict[str, Any]]:
    """归一化用例手工步骤快照（供 C2 严格索引、预期与必选语义校验）。"""
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_steps or []):
        if isinstance(item, dict):
            out.append({
                "index": idx,
                "action": str(item.get("action") or item.get("step") or item.get("name") or ""),
                "expected": str(item.get("expected") or ""),
                "required": bool(item.get("required", True)),
                "data_ref": str(item.get("data_ref") or ""),
            })
        else:
            out.append({"index": idx, "action": str(item), "expected": "", "required": True, "data_ref": ""})
    return out


def resolve_environment_snapshot(db: Session, project_id: int, environment_id: int | None) -> dict[str, Any]:
    """向后兼容入口：仅返回环境的公开脱敏投影。"""
    pub, _ = resolve_environment_bundle(db, project_id, environment_id)
    return pub


def _shared_policy(case: TestCase, asset_type: str | None, api: ApiDefinition | None) -> str:
    if asset_type == "api_definition" and api is not None:
        return "allow" if (case.is_idempotent or api.method.upper() in _SAFE_HTTP_METHODS) else "isolated"
    if asset_type == "scenario":
        return "allow" if case.is_idempotent else "isolated"
    return "isolated"


def _compute_dedupe_key(
    case: TestCase, target: CaseRunTargetOut, *, env_rev: str, policy: str, exe_asset_snap: dict[str, Any] | None
) -> str:
    if target.mode != "auto":
        return ""
    if policy != "allow":
        return f"iso:{target.asset_type}:{target.asset_id}:c{case.id}:l{target.link_id or 0}"
    sig = compute_keyed_digest(
        {
            "asset_type": target.asset_type, "asset_id": target.asset_id, "asset_revision": target.asset_revision,
            "asset_hash": (exe_asset_snap or {}).get("definition_hash") or (exe_asset_snap or {}).get("version"),
            "environment_revision": env_rev, "test_data": case.test_data or {}, "assertions": case.assertions or [],
        },
        purpose="dedupe_group",
    )[:20]
    return f"shared:{target.asset_type}:{target.asset_id}:{sig}"


def _load_auto_assets(
    db: Session, project_id: int, targets: list[CaseRunTargetOut]
) -> tuple[dict[int, ApiDefinition], dict[int, BusinessScenario]]:
    api_ids = {t.asset_id for t in targets if t.mode == "auto" and t.asset_type == "api_definition" and t.asset_id}
    sc_ids = {t.asset_id for t in targets if t.mode == "auto" and t.asset_type == "scenario" and t.asset_id}
    scenarios = {
        sc.id: sc
        for sc in db.scalars(
            select(BusinessScenario).where(
                BusinessScenario.project_id == project_id,
                BusinessScenario.id.in_(list(sc_ids)),
                BusinessScenario.deleted_at.is_(None),
            )
        ).all()
    } if sc_ids else {}
    for sc in scenarios.values():
        api_ids |= collect_scenario_api_ids(sc)
    apis = {
        a.id: a
        for a in db.scalars(
            select(ApiDefinition).where(
                ApiDefinition.project_id == project_id,
                ApiDefinition.id.in_(list(api_ids)),
                ApiDefinition.deleted_at.is_(None),
            )
        ).all()
    } if api_ids else {}
    return apis, scenarios


def _build_entry_pair(
    case: TestCase,
    t: CaseRunTargetOut,
    *,
    apis: dict[int, ApiDefinition],
    scenarios: dict[int, BusinessScenario],
    env_rev: str,
) -> tuple[dict[str, Any], dict[str, Any], str, str, str]:
    api_obj = apis.get(t.asset_id) if t.asset_type == "api_definition" and t.asset_id else None
    sc_obj = scenarios.get(t.asset_id) if t.asset_type == "scenario" and t.asset_id else None
    pub_snap, exe_snap = (
        snapshot_api_pair(api_obj)
        if api_obj is not None
        else (snapshot_scenario_pair(sc_obj, apis) if sc_obj is not None else (None, None))
    )
    policy = _shared_policy(case, t.asset_type, api_obj)
    dkey = _compute_dedupe_key(case, t, env_rev=env_rev, policy=policy, exe_asset_snap=exe_snap)
    gid = f"grp-{canonical_digest(dkey)[:12]}" if dkey else ""
    t.dedupe_key, t.group_id, t.shared_execution_policy = dkey, gid, policy

    raw_test_data = case.test_data if isinstance(case.test_data, dict) else {}
    raw_assertions = list(case.assertions or [])
    case_secrets = collect_potential_secrets([raw_test_data, raw_assertions], strict_header_mode=True)
    common_meta = {
        **t.model_dump(),
        "is_idempotent": bool(case.is_idempotent),
        "step_snapshot": normalize_step_snapshot(case.steps) if t.mode == "manual" else [],
        "preconditions": case.preconditions or "",
        "expected_result": case.expected_result or "",
    }
    pub_entry: dict[str, Any] = {
        **common_meta,
        "case_test_data": redact_sensitive_data(raw_test_data, known_secrets=case_secrets, strict_header_mode=True),
        "case_assertions": redact_sensitive_data(raw_assertions, known_secrets=case_secrets),
        "has_sensitive_material": bool(case_secrets) or bool((pub_snap or {}).get("has_sensitive_material")),
    }
    exe_entry: dict[str, Any] = {**common_meta, "case_test_data": raw_test_data, "case_assertions": raw_assertions}
    if t.mode == "auto" and pub_snap is not None and exe_snap is not None:
        pub_entry["asset_snapshot"] = pub_snap
        exe_entry["asset_snapshot"] = exe_snap
    return pub_entry, exe_entry, dkey, gid, policy


def build_execution_manifest(
    db: Session,
    *,
    project_id: int,
    cases: list[TestCase],
    targets: list[CaseRunTargetOut],
    environment_id: int | None,
    execution_set_id: int | None,
    execution_set_version: int | None,
    execution_mode: str = "serial",
    max_concurrency: int = 4,
    timeout_seconds: float = 15.0,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    """同时构建公开安全清单视图、去重组列表与受限完整可执行快照。"""
    pub_env, exe_env = resolve_environment_bundle(db, project_id, environment_id)
    case_map = {c.id: c for c in cases}
    apis, scenarios = _load_auto_assets(db, project_id, targets)

    pub_targets: list[dict[str, Any]] = []
    exe_targets: list[dict[str, Any]] = []
    groups_map: dict[str, dict[str, Any]] = {}
    for t in targets:
        pub_entry, exe_entry, dkey, gid, policy = _build_entry_pair(
            case_map[t.case_id], t, apis=apis, scenarios=scenarios, env_rev=pub_env["config_revision"]
        )
        pub_targets.append(pub_entry)
        exe_targets.append(exe_entry)
        if t.mode == "auto":
            grp = groups_map.setdefault(
                dkey,
                {
                    "group_id": gid, "dedupe_key": dkey, "asset_type": t.asset_type,
                    "asset_id": t.asset_id, "asset_revision": t.asset_revision,
                    "shared_execution_policy": policy, "target_case_ids": [],
                },
            )
            grp["target_case_ids"].append(t.case_id)

    cred_refs, missing_creds = resolve_credential_refs(db, project_id, [exe_env, exe_targets])
    exec_opts = {"execution_mode": execution_mode, "max_concurrency": max_concurrency, "timeout_seconds": timeout_seconds}
    ordered_revs = [{"case_id": c.id, "version": c.version} for c in cases]
    effective_config_version = compute_keyed_digest(
        {
            "project_id": project_id, "environment": exe_env, "execution_options": exec_opts,
            "ordered_case_revisions": ordered_revs, "credential_refs": cred_refs,
            "missing_credentials": missing_creds, "targets": exe_targets,
        },
        purpose="effective_config_version",
    )
    dedupe_groups = list(groups_map.values())
    public_manifest: dict[str, Any] = {
        "schema_version": MANIFEST_SCHEMA_VERSION, "project_id": project_id,
        "execution_set_id": execution_set_id, "execution_set_version": execution_set_version,
        "effective_config_version": effective_config_version, "environment": pub_env,
        "credential_refs": cred_refs, "missing_credentials": missing_creds,
        "execution_options": exec_opts, "ordered_case_revisions": ordered_revs,
        "targets": pub_targets, "dedupe_groups": dedupe_groups,
    }
    manifest_digest = canonical_digest(public_manifest)
    public_manifest["manifest_digest"] = manifest_digest
    executable_snapshot: dict[str, Any] = {
        "schema_version": "exec-snapshot-v1", "project_id": project_id,
        "manifest_digest": manifest_digest, "effective_config_version": effective_config_version,
        "environment": exe_env, "credential_refs": cred_refs, "missing_credentials": missing_creds,
        "execution_options": exec_opts, "targets": exe_targets,
    }
    return public_manifest, dedupe_groups, executable_snapshot
