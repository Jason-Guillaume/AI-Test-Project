"""执行资产快照构建器：环境/接口/业务场景/凭据的公开脱敏投影与完整可执行快照拆分（D0 / D1）。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.crypto import compute_keyed_digest
from app.core.errors import AppError
from app.core.redaction import collect_potential_secrets, redact_sensitive_data, redact_url
from app.modules.api_testing.models import ApiDefinition
from app.modules.api_testing.template_renderer import collect_credential_names
from app.modules.projects.models import Credential, Environment
from app.modules.test_management.models import BusinessScenario


def compute_environment_config_revision(env: Environment) -> str:
    """基于服务端密钥计算环境完整有效配置修订（覆盖地址、生产标记、请求头与变量）。"""
    return compute_keyed_digest(
        {
            "id": env.id, "project_id": env.project_id, "base_url": env.base_url,
            "is_production": bool(env.is_production), "headers": env.headers or {}, "variables": env.variables or {},
        },
        purpose="environment_config",
    )[:32]


def compute_credential_version_fingerprint(cred: Credential) -> str:
    """基于服务端密钥计算凭据当前版本指纹（绝不暴露明文或密文）。"""
    return compute_keyed_digest(
        {
            "id": cred.id, "project_id": cred.project_id, "name": cred.name, "kind": cred.kind,
            "ciphertext": cred.encrypted_value, "updated_at": cred.updated_at.isoformat() if cred.updated_at else "",
        },
        purpose="credential_version",
    )[:24]


def resolve_environment_bundle(
    db: Session, project_id: int, environment_id: int | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """同时构造环境的公开脱敏投影与完整可执行快照。"""
    if environment_id is None:
        return (
            {
                "environment_id": None, "name": "", "base_url": "", "is_production": False,
                "header_count": 0, "variable_count": 0, "has_sensitive_material": False,
                "config_revision": "env:none", "fingerprint": "env:none",
            },
            {
                "environment_id": None, "name": "", "base_url": "", "is_production": False,
                "headers": {}, "variables": {}, "config_revision": "env:none",
            },
        )
    env = db.scalar(select(Environment).where(Environment.id == environment_id, Environment.project_id == project_id))
    if env is None:
        raise AppError(404, "ENVIRONMENT_NOT_FOUND", "项目环境不存在")
    config_rev = compute_environment_config_revision(env)
    env_headers, env_vars = dict(env.headers or {}), dict(env.variables or {})
    has_secrets = bool(collect_potential_secrets([env.base_url, env_headers, env_vars], strict_header_mode=True))
    return (
        {
            "environment_id": env.id, "name": env.name, "base_url": redact_url(env.base_url),
            "is_production": bool(env.is_production), "header_count": len(env_headers),
            "variable_count": len(env_vars), "has_sensitive_material": has_secrets,
            "config_revision": config_rev, "fingerprint": config_rev[:24],
        },
        {
            "environment_id": env.id, "name": env.name, "base_url": env.base_url,
            "is_production": bool(env.is_production), "headers": env_headers,
            "variables": env_vars, "config_revision": config_rev,
        },
    )


def snapshot_api_pair(api: ApiDefinition) -> tuple[dict[str, Any], dict[str, Any]]:
    raw_headers, raw_query = dict(api.headers or {}), dict(api.query_params or {})
    raw_path_params, raw_cookies, raw_auth = dict(api.path_params or {}), dict(api.cookies or {}), dict(api.auth_config or {})
    def_hash = compute_keyed_digest(
        [api.method.upper(), api.path, raw_headers, raw_query, raw_path_params, raw_cookies, raw_auth, api.body_type, api.body_content],
        purpose="api_definition",
    )[:24]
    secrets_found = collect_potential_secrets(
        [api.path, raw_headers, raw_query, raw_cookies, raw_auth, api.body_content], strict_header_mode=True
    )
    pub = {
        "api_id": api.id, "version": api.version, "definition_hash": def_hash, "method": api.method.upper(),
        "path": redact_url(api.path),
        "headers": redact_sensitive_data(raw_headers, known_secrets=secrets_found, strict_header_mode=True),
        "query_params": redact_sensitive_data(raw_query, known_secrets=secrets_found, strict_header_mode=True),
        "body_type": api.body_type,
        "body_summary": redact_sensitive_data(api.body_content, known_secrets=secrets_found),
        "has_sensitive_material": bool(secrets_found or (raw_auth.get("type") not in (None, "", "none"))),
    }
    exe = {
        "api_id": api.id, "version": api.version, "definition_hash": def_hash, "method": api.method.upper(),
        "path": api.path, "headers": raw_headers, "query_params": raw_query, "path_params": raw_path_params,
        "cookies": raw_cookies, "auth_config": raw_auth, "body_type": api.body_type, "body_content": api.body_content,
    }
    return pub, exe


def collect_scenario_api_ids(sc: BusinessScenario) -> set[int]:
    ids: set[int] = set()
    for step_list in (sc.setup_steps or [], sc.steps or [], sc.teardown_steps or []):
        for st in step_list:
            if isinstance(st, dict) and st.get("api_definition_id"):
                ids.add(int(st["api_definition_id"]))
    return ids


def snapshot_scenario_pair(
    sc: BusinessScenario, apis_by_id: dict[int, ApiDefinition]
) -> tuple[dict[str, Any], dict[str, Any]]:
    pub_step_apis: dict[str, dict[str, Any]] = {}
    exe_step_apis: dict[str, dict[str, Any]] = {}
    for aid in sorted(collect_scenario_api_ids(sc)):
        if aid in apis_by_id:
            p_api, e_api = snapshot_api_pair(apis_by_id[aid])
            pub_step_apis[str(aid)] = p_api
            exe_step_apis[str(aid)] = e_api

    raw_setup, raw_steps, raw_teardown = list(sc.setup_steps or []), list(sc.steps or []), list(sc.teardown_steps or [])
    raw_assertions, raw_inputs = list(sc.assertions or []), dict(sc.input_params or {})
    sc_secrets = collect_potential_secrets([raw_inputs, raw_setup, raw_steps, raw_teardown, raw_assertions], strict_header_mode=True)
    sc_hash = compute_keyed_digest(
        [sc.version, raw_inputs, raw_setup, raw_steps, raw_teardown, raw_assertions, bool(sc.stop_on_failure), exe_step_apis],
        purpose="scenario_definition",
    )[:24]
    pub = {
        "scenario_id": sc.id, "version": sc.version, "definition_hash": sc_hash, "name": sc.name,
        "input_params": redact_sensitive_data(raw_inputs, known_secrets=sc_secrets, strict_header_mode=True),
        "setup_steps": redact_sensitive_data(raw_setup, known_secrets=sc_secrets, strict_header_mode=True),
        "steps": redact_sensitive_data(raw_steps, known_secrets=sc_secrets, strict_header_mode=True),
        "teardown_steps": redact_sensitive_data(raw_teardown, known_secrets=sc_secrets, strict_header_mode=True),
        "assertions": redact_sensitive_data(raw_assertions, known_secrets=sc_secrets),
        "stop_on_failure": bool(sc.stop_on_failure), "step_api_snapshots": pub_step_apis,
        "has_sensitive_material": bool(sc_secrets) or any(a.get("has_sensitive_material") for a in pub_step_apis.values()),
    }
    exe = {
        "scenario_id": sc.id, "version": sc.version, "definition_hash": sc_hash, "name": sc.name,
        "input_params": raw_inputs, "setup_steps": raw_setup, "steps": raw_steps, "teardown_steps": raw_teardown,
        "assertions": raw_assertions, "stop_on_failure": bool(sc.stop_on_failure), "step_api_snapshots": exe_step_apis,
    }
    return pub, exe


def resolve_credential_refs(
    db: Session, project_id: int, executable_objects: list[Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    """收集并解析全部被引用的项目凭据版本元数据（不存明文/密文）；同时返回缺失凭据名称列表。"""
    names: set[str] = set()
    for obj in executable_objects:
        collect_credential_names(obj, names)
    if not names:
        return [], []
    rows = db.scalars(select(Credential).where(Credential.project_id == project_id, Credential.name.in_(list(names)))).all()
    by_name = {c.name: c for c in rows}
    missing = sorted(names - set(by_name))
    refs = [
        {
            "credential_id": c.id, "name": c.name, "kind": c.kind,
            "version_fingerprint": compute_credential_version_fingerprint(c),
            "updated_at": c.updated_at.isoformat() if c.updated_at else "",
        }
        for _, c in sorted(by_name.items())
    ]
    return refs, missing
