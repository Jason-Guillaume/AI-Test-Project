"""不可变执行意图清单与规范摘要构建器（C1 / C2 / C6）。

核心职责：
1. 在预览与启动时基于同一规范算法生成不可变执行清单（ordered cases、步骤快照、接口/场景快照、绑定策略、环境指纹、去重组）；
2. 严禁将明文密钥、Token 或敏感请求头写入清单或任务载荷（环境配置仅记录引用 ID、基础地址与脱敏指纹）；
3. 仅当请求方法/幂等策略允许共享且输入、断言、修订与环境完全一致时合并去重，绝不共享有副作用的写操作。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.modules.api_testing.models import ApiDefinition
from app.modules.projects.models import Environment
from app.modules.test_management.models import BusinessScenario, TestCase
from app.modules.test_management.schemas.execution import CaseRunTargetOut

MANIFEST_SCHEMA_VERSION = "manifest-v1"
_SAFE_HTTP_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_SENSITIVE_KEY_MARKERS = ("auth", "token", "secret", "password", "passwd", "cookie", "key", "sign")


def canonical_digest(payload: Any) -> str:
    """计算结构化数据的确定性 SHA-256 摘要。"""
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _redact_mapping(data: dict[str, Any] | None) -> dict[str, Any]:
    """脱敏可能包含敏感字段的键值映射，保证清单载荷绝不落盘明文凭据。"""
    out: dict[str, Any] = {}
    for k, v in (data or {}).items():
        lk = str(k).lower()
        if any(marker in lk for marker in _SENSITIVE_KEY_MARKERS):
            out[str(k)] = f"<redacted:{canonical_digest(v)[:12]}>"
        else:
            out[str(k)] = v
    return out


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
    """解析环境引用与脱敏指纹（不存明文变量/密钥，变动即改变指纹触发冲突）。"""
    if environment_id is None:
        return {"environment_id": None, "name": "", "base_url": "", "is_production": False, "fingerprint": "env:none"}
    env = db.scalar(select(Environment).where(Environment.id == environment_id, Environment.project_id == project_id))
    if env is None:
        raise AppError(404, "ENVIRONMENT_NOT_FOUND", "项目环境不存在")
    fp = canonical_digest({
        "id": env.id,
        "name": env.name,
        "base_url": env.base_url,
        "is_production": env.is_production,
        "headers_hash": canonical_digest(env.headers or {}),
        "variables_hash": canonical_digest(env.variables or {}),
        "updated_at": env.updated_at.isoformat() if env.updated_at else "",
    })
    return {
        "environment_id": env.id,
        "name": env.name,
        "base_url": env.base_url,
        "is_production": bool(env.is_production),
        "fingerprint": fp[:24],
    }


def _snapshot_api(api: ApiDefinition) -> dict[str, Any]:
    return {
        "api_id": api.id,
        "version": api.version,
        "definition_hash": api.definition_hash or canonical_digest([
            api.method, api.path, api.headers, api.query_params, api.body_type, api.body_content,
        ])[:24],
        "method": api.method.upper(),
        "path": api.path,
        "headers": _redact_mapping(api.headers),
        "query_params": dict(api.query_params or {}),
        "body_type": api.body_type,
        "body_content": api.body_content,
        "has_redacted_headers": any(
            any(m in str(k).lower() for m in _SENSITIVE_KEY_MARKERS) for k in (api.headers or {})
        ),
    }


def _collect_scenario_api_ids(sc: BusinessScenario) -> set[int]:
    ids: set[int] = set()
    for step_list in (sc.setup_steps or [], sc.steps or [], sc.teardown_steps or []):
        for st in step_list:
            if isinstance(st, dict) and st.get("api_definition_id"):
                ids.add(int(st["api_definition_id"]))
    return ids


def _snapshot_scenario(sc: BusinessScenario, apis_by_id: dict[int, ApiDefinition]) -> dict[str, Any]:
    step_apis = {
        str(aid): _snapshot_api(apis_by_id[aid])
        for aid in sorted(_collect_scenario_api_ids(sc))
        if aid in apis_by_id
    }
    return {
        "scenario_id": sc.id,
        "version": sc.version,
        "name": sc.name,
        "input_params": _redact_mapping(sc.input_params),
        "setup_steps": list(sc.setup_steps or []),
        "steps": list(sc.steps or []),
        "teardown_steps": list(sc.teardown_steps or []),
        "assertions": list(sc.assertions or []),
        "stop_on_failure": bool(sc.stop_on_failure),
        "step_api_snapshots": step_apis,
    }


def _shared_policy(case: TestCase, asset_type: str | None, api: ApiDefinition | None) -> str:
    """仅当操作明确幂等或为只读安全 HTTP 方法时允许共享去重，禁止共享有副作用的写操作。"""
    if asset_type == "api_definition" and api is not None:
        if case.is_idempotent or api.method.upper() in _SAFE_HTTP_METHODS:
            return "allow"
        return "isolated"
    if asset_type == "scenario":
        return "allow" if case.is_idempotent else "isolated"
    return "isolated"


def _compute_dedupe_key(
    case: TestCase, target: CaseRunTargetOut, *, env_fp: str, policy: str, asset_snap: dict[str, Any] | None
) -> str:
    if target.mode != "auto":
        return ""
    if policy != "allow":
        # 禁止共享副作用操作：按 case_id + link_id 独立隔离执行组
        return f"iso:{target.asset_type}:{target.asset_id}:c{case.id}:l{target.link_id or 0}"
    sig = canonical_digest({
        "asset_type": target.asset_type,
        "asset_id": target.asset_id,
        "asset_revision": target.asset_revision,
        "asset_hash": (asset_snap or {}).get("definition_hash") or (asset_snap or {}).get("version"),
        "environment_fingerprint": env_fp,
        "test_data": case.test_data or {},
        "assertions": case.assertions or [],
    })[:20]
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
        api_ids |= _collect_scenario_api_ids(sc)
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


def _build_manifest_entry(
    case: TestCase,
    t: CaseRunTargetOut,
    *,
    apis: dict[int, ApiDefinition],
    scenarios: dict[int, BusinessScenario],
    env_fp: str,
) -> tuple[dict[str, Any], str, str, str]:
    api_obj = apis.get(t.asset_id) if t.asset_type == "api_definition" and t.asset_id else None
    sc_obj = scenarios.get(t.asset_id) if t.asset_type == "scenario" and t.asset_id else None
    asset_snap = (
        _snapshot_api(api_obj)
        if api_obj is not None
        else (_snapshot_scenario(sc_obj, apis) if sc_obj is not None else None)
    )
    policy = _shared_policy(case, t.asset_type, api_obj)
    dkey = _compute_dedupe_key(case, t, env_fp=env_fp, policy=policy, asset_snap=asset_snap)
    gid = f"grp-{canonical_digest(dkey)[:12]}" if dkey else ""
    t.dedupe_key, t.group_id, t.shared_execution_policy = dkey, gid, policy
    entry: dict[str, Any] = {
        **t.model_dump(),
        "is_idempotent": bool(case.is_idempotent),
        "case_test_data": _redact_mapping(case.test_data if isinstance(case.test_data, dict) else {}),
        "case_assertions": list(case.assertions or []),
        "step_snapshot": normalize_step_snapshot(case.steps) if t.mode == "manual" else [],
        "preconditions": case.preconditions or "",
        "expected_result": case.expected_result or "",
    }
    if t.mode == "auto" and asset_snap is not None:
        entry["asset_snapshot"] = asset_snap
    return entry, dkey, gid, policy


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
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """构造规范不可变执行清单，同时回填目标的 dedupe_key / group_id / shared_execution_policy。"""
    env_snap = resolve_environment_snapshot(db, project_id, environment_id)
    case_map = {c.id: c for c in cases}
    apis, scenarios = _load_auto_assets(db, project_id, targets)

    manifest_targets: list[dict[str, Any]] = []
    groups_map: dict[str, dict[str, Any]] = {}
    for t in targets:
        entry, dkey, gid, policy = _build_manifest_entry(
            case_map[t.case_id], t, apis=apis, scenarios=scenarios, env_fp=env_snap["fingerprint"]
        )
        manifest_targets.append(entry)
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

    dedupe_groups = list(groups_map.values())
    manifest_core = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "project_id": project_id,
        "execution_set_id": execution_set_id,
        "execution_set_version": execution_set_version,
        "environment": env_snap,
        "execution_options": {
            "execution_mode": execution_mode, "max_concurrency": max_concurrency, "timeout_seconds": timeout_seconds,
        },
        "ordered_case_revisions": [{"case_id": c.id, "version": c.version} for c in cases],
        "targets": manifest_targets,
        "dedupe_groups": dedupe_groups,
    }
    manifest_core["manifest_digest"] = canonical_digest(manifest_core)
    return manifest_core, dedupe_groups
