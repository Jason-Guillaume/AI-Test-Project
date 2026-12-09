"""E4 强制预览原子确认安全正负向单测（Auto-bind 与 Import 预览摘要、TTL、漂移、权限与幂等）。"""
from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.projects.models import ProjectMember
from app.modules.system.models import OrganizationMember
from app.modules.test_management.services import import_digest_guard
from tests.conftest import create_admin_and_login, register_and_login


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _setup_two_projects_with_members(client: TestClient, suffix: str) -> dict:
    """初始化管理员、两个普通成员（tester/other_tester）以及两个独立项目。"""
    _, admin_tok = create_admin_and_login(client, f"e4_adm_{suffix}", f"e4_adm_{suffix}@example.com")
    t1_id, t1_tok = register_and_login(client, f"e4_t1_{suffix}", f"e4_t1_{suffix}@example.com")
    t2_id, t2_tok = register_and_login(client, f"e4_t2_{suffix}", f"e4_t2_{suffix}@example.com")
    ah = _auth_header(admin_tok)
    org_id = client.post("/api/v1/organizations", headers=ah, json={"name": f"组织-{suffix}", "slug": f"e4-{suffix}"}).json()["id"]
    p1 = client.post("/api/v1/projects", headers=ah, json={"organization_id": org_id, "name": "主项目", "key": f"P1{suffix[:4].upper()}"}).json()["id"]
    p2 = client.post("/api/v1/projects", headers=ah, json={"organization_id": org_id, "name": "他项目", "key": f"P2{suffix[:4].upper()}"}).json()["id"]
    with SessionLocal() as db:
        db.add_all([
            OrganizationMember(organization_id=org_id, user_id=t1_id, role="member"),
            OrganizationMember(organization_id=org_id, user_id=t2_id, role="member"),
            ProjectMember(project_id=p1, user_id=t1_id, role="tester"),
            ProjectMember(project_id=p1, user_id=t2_id, role="tester"),
            ProjectMember(project_id=p2, user_id=t1_id, role="tester"),
        ])
        db.commit()
    return {
        "admin_h": ah, "t1_h": _auth_header(t1_tok), "t2_h": _auth_header(t2_tok),
        "t1_id": t1_id, "t2_id": t2_id, "org_id": org_id, "p1": p1, "p2": p2,
    }


def _create_api(client: TestClient, h: dict[str, str], pid: int, name: str, method: str, path: str) -> dict:
    r = client.post(f"/api/v1/projects/{pid}/apis", headers=h, json={"name": name, "method": method, "path": path, "body_type": "json"})
    assert r.status_code == 201, r.text
    return r.json()


def _create_case(client: TestClient, h: dict[str, str], pid: int, **payload: object) -> dict:
    r = client.post(f"/api/v1/projects/{pid}/test-cases", headers=h, json=payload)
    assert r.status_code == 201, r.text
    return r.json()


def test_autobind_rejects_missing_empty_invalid_forged_expired_and_replayed_digests(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Auto-bind 确认强制校验服务端签发 digest：缺失/空/格式错/伪造/过期/跨用户/跨项目均拒且零写入。"""
    env = _setup_two_projects_with_members(client, "abneg")
    p1, p2 = env["p1"], env["p2"]
    api1 = _create_api(client, env["t1_h"], p1, "查订单", "GET", "/v1/orders")
    _create_api(client, env["t1_h"], p2, "他项目查订单", "GET", "/v1/orders")
    c1 = _create_case(client, env["t1_h"], p1, title="订单查询", steps=[{"order": 1, "action": "GET /v1/orders"}])
    c2 = _create_case(client, env["t1_h"], p2, title="他项目订单", steps=[{"order": 1, "action": "GET /v1/orders"}])

    confirm_url = f"/api/v1/projects/{p1}/test-cases/auto-bind-apis"
    # 1. 缺失、空串、空白串 -> 400 且零写入
    for body in ({}, {"preview_digest": None}, {"preview_digest": ""}, {"preview_digest": "   "}):
        r = client.post(confirm_url, headers=env["t1_h"], json=body)
        assert r.status_code == 400 and r.json()["code"] == "PREVIEW_DIGEST_REQUIRED"

    # 2. 非法格式 -> 422；伪造 64 位十六进制（未经服务端 HMAC 签发）-> 409
    bad_fmt = client.post(confirm_url, headers=env["t1_h"], json={"preview_digest": "not-a-hex-digest"})
    assert bad_fmt.status_code == 422 and bad_fmt.json()["code"] == "PREVIEW_DIGEST_INVALID"
    forged = client.post(confirm_url, headers=env["t1_h"], json={"preview_digest": "a" * 64})
    assert forged.status_code == 409 and forged.json()["code"] == "PREVIEW_DIGEST_INVALID"

    # 3. 预览后跨用户（t2 重放 t1 的摘要）与跨项目（p1 摘要用于 p2）均返 409
    prev = client.post(f"/api/v1/projects/{p1}/test-cases/auto-bind-apis/preview", headers=env["t1_h"], json={})
    assert prev.status_code == 200 and prev.json()["preview_expires_at"]
    digest = prev.json()["preview_digest"]

    cross_user = client.post(confirm_url, headers=env["t2_h"], json={"preview_digest": digest})
    assert cross_user.status_code == 409 and cross_user.json()["code"] == "PREVIEW_DIGEST_MISMATCH"
    cross_proj = client.post(f"/api/v1/projects/{p2}/test-cases/auto-bind-apis", headers=env["t1_h"], json={"preview_digest": digest})
    assert cross_proj.status_code == 409 and cross_proj.json()["code"] == "PREVIEW_DIGEST_MISMATCH"

    # 4. 预览 TTL 过期 -> 409 PREVIEW_DIGEST_EXPIRED
    base_now = time.time()
    monkeypatch.setattr(import_digest_guard.time, "time", lambda: base_now + import_digest_guard.PREVIEW_DIGEST_TTL_SECONDS + 5)
    expired = client.post(confirm_url, headers=env["t1_h"], json={"preview_digest": digest})
    assert expired.status_code == 409 and expired.json()["code"] == "PREVIEW_DIGEST_EXPIRED"

    # 全程零写入验证
    c1_now = client.get(f"/api/v1/projects/{p1}/test-cases/{c1['id']}", headers=env["t1_h"]).json()
    c2_now = client.get(f"/api/v1/projects/{p2}/test-cases/{c2['id']}", headers=env["t1_h"]).json()
    assert c1_now["api_definition_id"] is None and c1_now["version"] == c1["version"]
    assert c2_now["api_definition_id"] is None and c2_now["version"] == c2["version"]
    assert api1["id"] > 0


def test_autobind_drift_role_change_and_selection_lock(client: TestClient) -> None:
    """验证预览锁定目标篡改、并发版本漂移与权限降级均返 4xx 且零写入。"""
    env = _setup_two_projects_with_members(client, "abdrf")
    p1 = env["p1"]
    api_upper = _create_api(client, env["t1_h"], p1, "大写条目", "GET", "/v1/Items")
    c_upper = _create_case(client, env["t1_h"], p1, title="大写路径", case_type="manual", steps=[{"order": 1, "action": "GET /v1/Items"}])
    c_other = _create_case(client, env["t1_h"], p1, title="另一用例", case_type="manual", steps=[{"order": 1, "action": "GET /v1/Items"}])
    prev_url = f"/api/v1/projects/{p1}/test-cases/auto-bind-apis/preview"
    conf_url = f"/api/v1/projects/{p1}/test-cases/auto-bind-apis"

    # 1. 预览时锁定 selected_case_ids，确认时篡改目标集合 -> 409
    locked_prev = client.post(prev_url, headers=env["t1_h"], json={"selected_case_ids": [c_upper["id"]]}).json()
    tamper_sel = client.post(conf_url, headers=env["t1_h"], json={"preview_digest": locked_prev["preview_digest"], "selected_case_ids": [c_other["id"]]})
    assert tamper_sel.status_code == 409 and tamper_sel.json()["code"] == "PREVIEW_DIGEST_MISMATCH"

    # 2. 预览后 API 定义发生并发契约/版本变更 -> 409 零写入
    prev_api = client.post(prev_url, headers=env["t1_h"], json={}).json()
    patched = client.patch(
        f"/api/v1/projects/{p1}/apis/{api_upper['id']}",
        headers=env["t1_h"],
        json={"name": "大写条目-v2", "query_params": {"page": "1"}},
    )
    assert patched.status_code == 200 and patched.json()["version"] == api_upper["version"] + 1
    drift_api = client.post(conf_url, headers=env["t1_h"], json={"preview_digest": prev_api["preview_digest"]})
    assert drift_api.status_code == 409 and drift_api.json()["code"] == "PREVIEW_DIGEST_MISMATCH"

    # 3. 预览后到提交前权限被降级为 viewer -> 403 且零写入
    prev_role = client.post(prev_url, headers=env["t2_h"], json={}).json()
    with SessionLocal() as db:
        pm = db.query(ProjectMember).filter_by(project_id=p1, user_id=env["t2_id"]).one()
        pm.role = "viewer"
        db.commit()
    demoted = client.post(conf_url, headers=env["t2_h"], json={"preview_digest": prev_role["preview_digest"]})
    assert demoted.status_code == 403
    assert client.get(f"/api/v1/projects/{p1}/test-cases/{c_upper['id']}", headers=env["t1_h"]).json()["api_definition_id"] is None


def test_autobind_cross_project_ambiguity_no_hidden_reclassify_and_idempotency(client: TestClient) -> None:
    """验证跨项目 ID 隔离、歧义路径保护、无隐藏重分类、大小写敏感与确定性幂等重试。"""
    env = _setup_two_projects_with_members(client, "absec")
    p1, p2 = env["p1"], env["p2"]
    api_upper = _create_api(client, env["t1_h"], p1, "大写条目", "GET", "/v1/Items")
    api_lower = _create_api(client, env["t1_h"], p1, "小写条目", "GET", "/v1/items")
    api_other = _create_api(client, env["t1_h"], p1, "已有接口", "POST", "/v1/other")
    api_p2 = _create_api(client, env["t1_h"], p2, "他项目接口", "GET", "/v1/Items")

    c_upper = _create_case(client, env["t1_h"], p1, title="大写路径", case_type="manual", steps=[{"order": 1, "action": "GET /v1/Items"}])
    c_already = _create_case(client, env["t1_h"], p1, title="已绑手工用例", case_type="manual", api_definition_id=api_other["id"])
    c_amb = _create_case(client, env["t1_h"], p1, title="歧义路径", steps=[{"order": 1, "action": "GET /v1/Items"}, {"order": 2, "action": "GET /v1/items"}])
    c_p2 = _create_case(client, env["t1_h"], p2, title="他项目用例", steps=[{"order": 1, "action": "GET /v1/Items"}])

    prev_url = f"/api/v1/projects/{p1}/test-cases/auto-bind-apis/preview"
    conf_url = f"/api/v1/projects/{p1}/test-cases/auto-bind-apis"

    prev_clean = client.post(prev_url, headers=env["t1_h"], json={"set_case_type_api": True, "overwrite_existing": False}).json()
    cand_map = {it["case_id"]: it for it in prev_clean["candidates"]}
    assert cand_map[c_upper["id"]]["matched_api_definition_id"] == api_upper["id"]
    assert cand_map[c_amb["id"]]["is_ambiguous"] is True

    # 仅传 selected_case_ids 包含歧义用例时拒绝盲绑并返回 AMBIGUOUS_DECISION_REQUIRED
    amb_only = client.post(
        conf_url, headers=env["t1_h"],
        json={"preview_digest": prev_clean["preview_digest"], "set_case_type_api": True, "selected_case_ids": [c_amb["id"]]},
    )
    assert amb_only.status_code == 200 and amb_only.json()["updated"] == 0
    assert amb_only.json()["failures"][0]["code"] == "AMBIGUOUS_DECISION_REQUIRED"

    # 显式批准提交（含跨项目注入），验证仅应用合法项、无隐藏重分类、逐条 results 与重试确定性幂等
    prev_apply = client.post(prev_url, headers=env["t1_h"], json={"set_case_type_api": True, "overwrite_existing": False}).json()
    confirm_payload = {
        "preview_digest": prev_apply["preview_digest"],
        "set_case_type_api": True,
        "overwrite_existing": False,
        "selected_bindings": [
            {"case_id": c_upper["id"], "api_definition_id": api_upper["id"]},
            {"case_id": c_amb["id"], "api_definition_id": api_lower["id"]},
            {"case_id": c_p2["id"], "api_definition_id": api_upper["id"]},
            {"case_id": c_upper["id"], "api_definition_id": api_p2["id"]},
        ],
    }
    first = client.post(conf_url, headers=env["t1_h"], json=confirm_payload)
    assert first.status_code == 200, first.text
    fdata = first.json()
    assert fdata["updated"] == 2 and fdata["stale"] == 1 and fdata["unresolved"] == 1 and len(fdata["results"]) == 4
    c_already_after = client.get(f"/api/v1/projects/{p1}/test-cases/{c_already['id']}", headers=env["t1_h"]).json()
    assert c_already_after["case_type"] == "manual" and c_already_after["version"] == c_already["version"]
    assert client.get(f"/api/v1/projects/{p2}/test-cases/{c_p2['id']}", headers=env["t1_h"]).json()["api_definition_id"] is None

    c_upper_v = client.get(f"/api/v1/projects/{p1}/test-cases/{c_upper['id']}", headers=env["t1_h"]).json()["version"]
    retry = client.post(conf_url, headers=env["t1_h"], json=confirm_payload)
    assert retry.status_code == 200 and retry.json()["updated"] == 0
    assert client.get(f"/api/v1/projects/{p1}/test-cases/{c_upper['id']}", headers=env["t1_h"]).json()["version"] == c_upper_v

    client.patch(f"/api/v1/projects/{p1}/test-cases/{c_upper['id']}", headers=env["t1_h"], json={"title": "外部并发编辑"})
    assert client.post(conf_url, headers=env["t1_h"], json=confirm_payload).status_code == 409


def test_import_confirm_security_digest_ttl_actor_concurrency_and_rbac(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Import 确认强制服务端签发摘要：缺失/空/伪造/过期/跨用户/跨项目/并发覆盖漂移/降权均拒且零写入。"""
    env = _setup_two_projects_with_members(client, "impsec")
    p1, p2 = env["p1"], env["p2"]
    csv_bytes = "外部编号,标题,优先级,预期结果\nIMP-1,导入安全用例,P1,返回成功\n".encode("utf-8-sig")

    prev_url = f"/api/v1/projects/{p1}/test-cases/import/preview"
    conf_url = f"/api/v1/projects/{p1}/test-cases/import/confirm"

    # 1. 缺失/空/空白 digest -> 400 且零写入；格式错误 -> 422；伪造 64 位 hex -> 409
    for data in ({}, {"preview_digest": ""}, {"preview_digest": "   "}):
        r = client.post(conf_url, headers=env["t1_h"], files={"file": ("c.csv", csv_bytes, "text/csv")}, data=data)
        assert r.status_code == 400 and r.json()["code"] == "IMPORT_PREVIEW_DIGEST_REQUIRED"
    bad = client.post(conf_url, headers=env["t1_h"], files={"file": ("c.csv", csv_bytes, "text/csv")}, data={"preview_digest": "xyz"})
    assert bad.status_code == 422 and bad.json()["code"] == "IMPORT_PREVIEW_DIGEST_INVALID"
    forged = client.post(conf_url, headers=env["t1_h"], files={"file": ("c.csv", csv_bytes, "text/csv")}, data={"preview_digest": "b" * 64})
    assert forged.status_code == 409 and forged.json()["code"] == "IMPORT_PREVIEW_DIGEST_INVALID"
    assert client.get(f"/api/v1/projects/{p1}/test-cases", headers=env["t1_h"]).json()["total"] == 0

    # 2. 预览摘要绑定 actor_user_id 与 project_id（跨用户/跨项目重放返 409）
    prev = client.post(prev_url, headers=env["t1_h"], files={"file": ("c.csv", csv_bytes, "text/csv")})
    assert prev.status_code == 200 and prev.json()["preview_expires_at"]
    digest = prev.json()["preview_digest"]

    cross_user = client.post(conf_url, headers=env["t2_h"], files={"file": ("c.csv", csv_bytes, "text/csv")}, data={"preview_digest": digest})
    assert cross_user.status_code == 409 and cross_user.json()["code"] == "IMPORT_PREVIEW_DIGEST_MISMATCH"
    cross_proj = client.post(
        f"/api/v1/projects/{p2}/test-cases/import/confirm", headers=env["t1_h"],
        files={"file": ("c.csv", csv_bytes, "text/csv")}, data={"preview_digest": digest},
    )
    assert cross_proj.status_code == 409 and cross_proj.json()["code"] == "IMPORT_PREVIEW_DIGEST_MISMATCH"

    # 3. 过期预览 -> 409 IMPORT_PREVIEW_DIGEST_EXPIRED
    base_now = time.time()
    monkeypatch.setattr(import_digest_guard.time, "time", lambda: base_now + import_digest_guard.PREVIEW_DIGEST_TTL_SECONDS + 10)
    exp_resp = client.post(conf_url, headers=env["t1_h"], files={"file": ("c.csv", csv_bytes, "text/csv")}, data={"preview_digest": digest})
    assert exp_resp.status_code == 409 and exp_resp.json()["code"] == "IMPORT_PREVIEW_DIGEST_EXPIRED"
    monkeypatch.undo()

    # 4. 合法预览并确认创建
    prev_ok = client.post(prev_url, headers=env["t1_h"], files={"file": ("c.csv", csv_bytes, "text/csv")}).json()
    conf_ok = client.post(
        conf_url, headers=env["t1_h"], files={"file": ("c.csv", csv_bytes, "text/csv")},
        data={"preview_digest": prev_ok["preview_digest"]},
    )
    assert conf_ok.status_code == 200 and conf_ok.json()["created"] == 1
    case_id = conf_ok.json()["created_case_ids"][0]

    # 5. duplicate_strategy=overwrite 预览后，目标用例被并发编辑导致版本变化 -> 409 拒绝覆盖
    prev_ow = client.post(
        prev_url, headers=env["t1_h"], files={"file": ("c.csv", csv_bytes, "text/csv")},
        data={"duplicate_strategy": "overwrite"},
    ).json()
    client.patch(f"/api/v1/projects/{p1}/test-cases/{case_id}", headers=env["t1_h"], json={"expected_result": "人工并发更新"})
    drift_ow = client.post(
        conf_url, headers=env["t1_h"], files={"file": ("c.csv", csv_bytes, "text/csv")},
        data={"duplicate_strategy": "overwrite", "preview_digest": prev_ow["preview_digest"]},
    )
    assert drift_ow.status_code == 409 and drift_ow.json()["code"] == "IMPORT_PREVIEW_DIGEST_MISMATCH"
    assert client.get(f"/api/v1/projects/{p1}/test-cases/{case_id}", headers=env["t1_h"]).json()["expected_result"] == "人工并发更新"

    # 6. 预览后用户被移出项目 -> 404 且零写入
    prev_rm = client.post(prev_url, headers=env["t2_h"], files={"file": ("c.csv", csv_bytes, "text/csv")}).json()
    with SessionLocal() as db:
        db.query(ProjectMember).filter_by(project_id=p1, user_id=env["t2_id"]).delete()
        db.commit()
    rm_resp = client.post(
        conf_url, headers=env["t2_h"], files={"file": ("c.csv", csv_bytes, "text/csv")},
        data={"preview_digest": prev_rm["preview_digest"]},
    )
    assert rm_resp.status_code in {403, 404}
    assert json.loads(client.get(f"/api/v1/projects/{p1}/test-cases", headers=env["t1_h"]).text)["total"] == 1
