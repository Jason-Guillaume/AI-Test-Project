"""知识中心审计第二批回归测试：预算契约（KC-02/KC-03）、续跑覆写（KC-04）与模型绑定校验（KC-09）。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.core.errors import AppError
from app.modules.agents.models import ModelConfig
from app.modules.knowledge.summaries.budget import SummaryBudgetPolicy, plan_budget
from app.modules.knowledge.summaries.model_binding import resolve_effective_summary_model
from app.modules.projects.models import Project, ProjectMember
from app.modules.system.models import Organization, OrganizationMember
from tests.conftest import register_and_login


def _setup_org_proj(client: TestClient, slug: str) -> tuple[dict[str, str], int, int, int]:
    uid, token = register_and_login(client, f"u_{slug}", f"{slug}@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    with SessionLocal() as db:
        org = Organization(name=f"Org-{slug}", slug=f"org-{slug}", created_by=uid)
        db.add(org)
        db.flush()
        proj = Project(organization_id=org.id, name=f"Proj-{slug}", key=slug.upper()[:16], created_by=uid)
        db.add(proj)
        db.flush()
        db.add(OrganizationMember(organization_id=org.id, user_id=uid, role="owner"))
        db.add(ProjectMember(project_id=proj.id, user_id=uid, role="owner"))
        db.commit()
        return headers, uid, org.id, proj.id


def test_kc02_budget_fields_persist_and_nested_patch_preserves_unedited_fields(client: TestClient) -> None:
    """KC-02：预算配置字段经 API 持久化不丢弃，且局部 PATCH 仅修改指定字段不覆盖已有预算与检索配置。"""
    headers, _, _, proj_id = _setup_org_proj(client, "kc02budget")

    create_resp = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/bases",
        headers=headers,
        json={
            "name": "预算持久化库",
            "summary_config": {
                "auto_summarize": False,
                "prompt_version": "kc-summary-custom-v2",
                "max_input_tokens": 500,
                "max_output_tokens": 200,
                "max_total_tokens": 700,
                "max_calls": 1,
                "max_cost_usd": 0.01,
                "max_wall_clock_seconds": 10,
                "timeout_seconds": 30,
                "max_retries": 2,
            },
            "retrieval_config": {
                "rerank_top_n": 18,
                "deduplicate_by_document": True,
            },
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    kb = create_resp.json()
    sc = kb["summary_config_json"]
    assert sc["max_calls"] == 1
    assert sc["max_cost_usd"] == pytest.approx(0.01)
    assert sc["max_total_tokens"] == 700
    assert sc["max_wall_clock_seconds"] == pytest.approx(10.0)
    assert sc["prompt_version"] == "kc-summary-custom-v2"

    # 仅切换 auto_summarize，其余预算/提示词/检索字段必须保持不变
    patch_resp = client.patch(
        f"/api/v1/projects/{proj_id}/knowledge/bases/{kb['id']}",
        headers=headers,
        json={"summary_config": {"auto_summarize": True}},
    )
    assert patch_resp.status_code == 200, patch_resp.text
    updated = patch_resp.json()
    usc = updated["summary_config_json"]
    assert usc["auto_summarize"] is True
    assert usc["max_calls"] == 1
    assert usc["max_cost_usd"] == pytest.approx(0.01)
    assert usc["max_total_tokens"] == 700
    assert usc["max_wall_clock_seconds"] == pytest.approx(10.0)
    assert usc["prompt_version"] == "kc-summary-custom-v2"
    assert updated["retrieval_config_json"]["rerank_top_n"] == 18
    assert updated["retrieval_config_json"]["deduplicate_by_document"] is True


def test_kc03_budget_rejects_zero_negative_nonfinite_and_total_smaller_than_single_call(client: TestClient) -> None:
    """KC-03：拒绝零值、负数、非有限值及总预算小于单次预算之和，绝不静默放宽；未知价格+费用上限 fail-closed。"""
    headers, _, _, proj_id = _setup_org_proj(client, "kc03caps")

    bad_payloads = [
        {"max_calls": 0},
        {"max_calls": -1},
        {"max_wall_clock_seconds": 0},
        {"max_cost_usd": 0},
        {"max_cost_usd": -0.5},
        {"max_input_tokens": 6000, "max_output_tokens": 1500, "max_total_tokens": 1000},
    ]
    for bad in bad_payloads:
        r = client.post(
            f"/api/v1/projects/{proj_id}/knowledge/bases",
            headers=headers,
            json={"name": "非法预算库", "summary_config": bad},
        )
        assert r.status_code == 422, f"payload {bad} should return 422, got {r.status_code}: {r.text}"

    # 策略解析层也必须拒绝零值、非有限与总量小于单次之和
    with pytest.raises(AppError):
        SummaryBudgetPolicy.from_kb_config({"max_calls": 0})
    with pytest.raises(AppError):
        SummaryBudgetPolicy.from_kb_config({"max_wall_clock_seconds": 0})
    with pytest.raises(AppError):
        SummaryBudgetPolicy.from_kb_config({"max_cost_usd": float("nan")})
    with pytest.raises(AppError):
        SummaryBudgetPolicy.from_kb_config(
            {"max_input_tokens": 6000, "max_output_tokens": 1500, "max_total_tokens": 1000}
        )

    # 未知定价 + 费用上限必须 fail-closed
    unknown_price_policy = SummaryBudgetPolicy.from_kb_config({"max_cost_usd": 0.5}, pricing=None)
    planned = plan_budget(unknown_price_policy, source_chars=200)
    assert planned["within_policy"] is False


def test_kc09_summary_model_binding_validates_org_active_kind_and_fail_closed(client: TestClient) -> None:
    """KC-09：创建/更新知识库时校验 summary_model_id 存在、启用、同组织且为 chat；失效绑定绝不静默回退默认模型。"""
    headers_a, uid_a, org_a, proj_a = _setup_org_proj(client, "kc09orga")
    _, uid_b, org_b, _ = _setup_org_proj(client, "kc09orgb")

    with SessionLocal() as db:
        org_a_default = ModelConfig(
            organization_id=org_a, name="A默认Chat", provider="test_double", model_kind="chat",
            model_id="chat-a-def", base_url="https://api.example.com/v1", is_default=True, is_active=True,
        )
        org_a_disabled = ModelConfig(
            organization_id=org_a, name="A停用Chat", provider="test_double", model_kind="chat",
            model_id="chat-a-off", base_url="https://api.example.com/v1", is_default=False, is_active=False,
        )
        org_a_embed = ModelConfig(
            organization_id=org_a, name="A向量模型", provider="test_double", model_kind="embedding",
            model_id="emb-a", base_url="https://api.example.com/v1", is_default=False, is_active=True,
        )
        org_b_chat = ModelConfig(
            organization_id=org_b, name="B组织Chat", provider="test_double", model_kind="chat",
            model_id="chat-b", base_url="https://api.example.com/v1", is_default=False, is_active=True,
        )
        org_a_active = ModelConfig(
            organization_id=org_a, name="A可用Chat", provider="test_double", model_kind="chat",
            model_id="chat-a-ok", base_url="https://api.example.com/v1", is_default=False, is_active=True,
        )
        db.add_all([org_a_default, org_a_disabled, org_a_embed, org_b_chat, org_a_active])
        db.commit()
        ids = {
            "disabled": org_a_disabled.id,
            "embed": org_a_embed.id,
            "other_org": org_b_chat.id,
            "active": org_a_active.id,
        }

    # 不存在 ID、停用 ID、跨组织 ID 均应受控拒绝
    for bad_id in (999999, ids["disabled"], ids["other_org"]):
        r = client.post(
            f"/api/v1/projects/{proj_a}/knowledge/bases",
            headers=headers_a,
            json={"name": "非法模型绑定库", "summary_model_id": bad_id},
        )
        assert r.status_code in (400, 404), f"bad summary_model_id={bad_id} got {r.status_code}: {r.text}"

    # embedding 类型误绑到 summary_model_id 应返回 400
    r_kind = client.post(
        f"/api/v1/projects/{proj_a}/knowledge/bases",
        headers=headers_a,
        json={"name": "错类型模型绑定库", "summary_model_id": ids["embed"]},
    )
    assert r_kind.status_code == 400

    # 合法模型创建成功，随后把该模型停用，运行时解析必须 fail-closed 不可用而非静默回退到 org_a_default
    ok_kb = client.post(
        f"/api/v1/projects/{proj_a}/knowledge/bases",
        headers=headers_a,
        json={"name": "合法模型绑定库", "summary_model_id": ids["active"]},
    )
    assert ok_kb.status_code == 201
    kb_id = ok_kb.json()["id"]

    with SessionLocal() as db:
        m = db.get(ModelConfig, ids["active"])
        assert m is not None
        m.is_active = False
        db.commit()

        from app.modules.knowledge.models import KnowledgeBase

        kb_obj = db.get(KnowledgeBase, kb_id)
        binding = resolve_effective_summary_model(db, org_a, kb=kb_obj)
        assert binding.available is False
        assert binding.source == "unavailable"

    # 允许通过 null 主动清空绑定
    clear_resp = client.patch(
        f"/api/v1/projects/{proj_a}/knowledge/bases/{kb_id}",
        headers=headers_a,
        json={"summary_model_id": None},
    )
    assert clear_resp.status_code == 200
    assert clear_resp.json()["summary_model_id"] is None


def test_kc04_continuation_rejects_budget_override_and_enforces_root_exhaustion(client: TestClient) -> None:
    """KC-04：续跑传入 budget_override 必须明确返回 409 BUDGET_OVERRIDE_NOT_ALLOWED，禁止放宽冻结根预算。"""
    headers, _, org_id, proj_id = _setup_org_proj(client, "kc04cont")
    kb = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/bases",
        headers=headers,
        json={"name": "续跑预算库"},
    ).json()
    for i in range(3):
        client.post(
            f"/api/v1/projects/{proj_id}/knowledge/documents",
            headers=headers,
            json={"title": f"文档{i}", "content": f"# 标题{i}\n内容 {i} 用于多批续跑测试", "knowledge_base_id": kb["id"]},
        )

    submit = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/summary-jobs",
        headers=headers,
        json={
            "scope_type": "base",
            "knowledge_base_id": kb["id"],
            "max_batch_documents": 1,
            "allow_extractive_fallback": True,
        },
    )
    assert submit.status_code == 201, submit.text
    job_id = submit.json()["job_id"]

    # 模拟根任务完成且已耗尽预算
    from app.modules.execution.models import Job

    with SessionLocal() as db:
        job = db.get(Job, job_id)
        assert job is not None
        job.status = "succeeded"
        job.usage_json = {"calls": 20, "budget_exceeded": True, "limit_kind": "calls"}
        db.commit()

    # 尝试传 budget_override 放宽限额，必须直接 409 拒绝
    override_resp = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/summary-jobs/{job_id}/continue",
        headers=headers,
        json={"budget_override": {"max_calls": 100}},
    )
    assert override_resp.status_code == 409
    assert override_resp.json()["code"] == "BUDGET_OVERRIDE_NOT_ALLOWED"

    # 不传 budget_override 时因根预算已耗尽返回 409 BUDGET_EXHAUSTED
    exhausted_resp = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/summary-jobs/{job_id}/continue",
        headers=headers,
        json={},
    )
    assert exhausted_resp.status_code == 409
    assert exhausted_resp.json()["code"] == "BUDGET_EXHAUSTED"


def test_kc13_chunk_size_and_overlap_boundaries(client: TestClient) -> None:
    """KC-13：统一分块与检索单块下限为 64，且强制要求 overlap < chunk_size/max_size。"""
    headers, _, _, proj_id = _setup_org_proj(client, "kc13chunk")

    # 64 与 99 均可合法保存（overlap 须小于 64）
    ok_64 = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/bases",
        headers=headers,
        json={
            "name": "小块库64",
            "chunking_config": {"max_size": 64, "overlap": 16},
            "retrieval_config": {"chunk_size": 64, "chunk_overlap": 16},
        },
    )
    assert ok_64.status_code == 201, ok_64.text

    # 63 越界拒绝
    bad_63 = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/bases",
        headers=headers,
        json={"name": "越界库63", "retrieval_config": {"chunk_size": 63, "chunk_overlap": 10}},
    )
    assert bad_63.status_code == 422

    # overlap >= chunk_size 拒绝
    bad_overlap = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/bases",
        headers=headers,
        json={"name": "重叠超界库", "retrieval_config": {"chunk_size": 100, "chunk_overlap": 100}},
    )
    assert bad_overlap.status_code == 422

