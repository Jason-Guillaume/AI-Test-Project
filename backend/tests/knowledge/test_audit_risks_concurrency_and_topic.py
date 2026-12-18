"""知识中心审计候选风险验证测试：并发重试互斥幂等（R01）与 Topic 续跑最后一批范围一致性（R02）。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.execution.models import Job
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


def test_r01_repeated_retry_of_failed_job_is_mutually_exclusive_and_idempotent(client: TestClient) -> None:
    """R01：同一失败任务多次并发/连续重试仅创建一个活跃重试任务，且根预算耗尽时拒绝重试。"""
    headers, _, _, proj_id = _setup_org_proj(client, "r01retry")
    kb = client.post(f"/api/v1/projects/{proj_id}/knowledge/bases", headers=headers, json={"name": "重试测试库"}).json()
    doc = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/documents",
        headers=headers,
        json={"title": "重试文档", "content": "# 标题\n\n测试正文内容", "knowledge_base_id": kb["id"]},
    ).json()

    submit = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/summary-jobs",
        headers=headers,
        json={"scope_type": "document", "document_id": doc["id"], "allow_extractive_fallback": True},
    )
    assert submit.status_code == 201, submit.text
    job_id = submit.json()["job_id"]

    with SessionLocal() as db:
        job = db.get(Job, job_id)
        assert job is not None
        job.status = "failed"
        db.commit()

    # 连续发起 3 次重试，必须幂等返回同一个活跃重试任务（仅新增 1 个 job）
    retry_ids: list[int] = []
    for _ in range(3):
        r = client.post(f"/api/v1/projects/{proj_id}/knowledge/summary-jobs/{job_id}/retry", headers=headers)
        assert r.status_code in (200, 201), r.text
        retry_ids.append(r.json()["job_id"])

    assert len(set(retry_ids)) == 1, f"连续重试产生了多个并发任务: {retry_ids}"
    assert retry_ids[0] != job_id

    # 若活跃任务也失败且根预算已耗尽，再次重试必须返回 409 BUDGET_EXHAUSTED
    with SessionLocal() as db:
        active_job = db.get(Job, retry_ids[0])
        root_job = db.get(Job, job_id)
        assert active_job is not None and root_job is not None
        active_job.status = "failed"
        root_job.usage_json = {"calls": 20, "budget_exceeded": True, "limit_kind": "calls"}
        db.commit()

    exhausted_retry = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/summary-jobs/{retry_ids[0]}/retry",
        headers=headers,
    )
    assert exhausted_retry.status_code == 409
    assert exhausted_retry.json()["code"] == "BUDGET_EXHAUSTED"


def test_r02_topic_continuation_last_single_doc_batch_does_not_drift(client: TestClient) -> None:
    """R02：项目级 topic 摘要未指定 KB、共 3 篇按每批 2 篇续跑，最后一批仅 1 篇时绝不误报 SCOPE_MEMBERSHIP_DRIFTED。"""
    headers, _, _, proj_id = _setup_org_proj(client, "r02topic")
    kb = client.post(f"/api/v1/projects/{proj_id}/knowledge/bases", headers=headers, json={"name": "主题续跑库"}).json()
    for i in range(3):
        client.post(
            f"/api/v1/projects/{proj_id}/knowledge/documents",
            headers=headers,
            json={
                "title": f"主题文档{i}",
                "content": f"# 章节{i}\n\n主题续跑内容 {i}",
                "category": "requirement",
                "knowledge_base_id": kb["id"],
            },
        )

    # 项目级 topic（不传 knowledge_base_id），每批 2 篇 -> 第 1 批 2 篇，第 2 批仅剩 1 篇
    batch1 = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/summary-jobs",
        headers=headers,
        json={
            "scope_type": "topic",
            "category": "requirement",
            "max_batch_documents": 2,
            "allow_extractive_fallback": True,
        },
    )
    assert batch1.status_code == 201, batch1.text
    job1_id = batch1.json()["job_id"]

    with SessionLocal() as db:
        job1 = db.get(Job, job1_id)
        assert job1 is not None
        job1.status = "succeeded"
        db.commit()

    # 续跑最后一批（仅 1 篇文档），绝不能误报 409 SCOPE_MEMBERSHIP_DRIFTED
    batch2 = client.post(
        f"/api/v1/projects/{proj_id}/knowledge/summary-jobs/{job1_id}/continue",
        headers=headers,
        json={},
    )
    assert batch2.status_code in (200, 201), batch2.text
    assert batch2.json()["job_id"] != job1_id
