"""旧版独立会话提示词的 Skill 加载：按 Token 预算裁剪并显式标注，禁止固定字符数静默截断。"""
from __future__ import annotations

from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.core.database import SessionLocal
from app.modules.agents.models import AgentSkill
from app.modules.agents.run_persistence import assemble_system_prompt
from tests.conftest import create_admin_and_login


def _create_project(client: TestClient) -> int:
    _, token = create_admin_and_login(client, "skill_budget_admin", "skill_budget_admin@example.com")
    headers = {"Authorization": f"Bearer {token}"}
    org_id = client.post("/api/v1/organizations", headers=headers, json={"name": "预算部", "slug": "budget-org"}).json()["id"]
    return client.post(
        "/api/v1/projects", headers=headers, json={"organization_id": org_id, "name": "预算项目", "key": "BUDGET"},
    ).json()["id"]


def test_legacy_session_prompt_loads_skill_by_token_budget_not_char_slice(client: TestClient) -> None:
    project_id = _create_project(client)
    long_body = "".join(f"第{i}条测试规范：校验接口返回码与字段完整性。\n" for i in range(800))
    with SessionLocal() as db:
        db.add(AgentSkill(project_id=project_id, slug="long-skill", name="长规范", markdown_content=long_body, version="2.1.0"))
        db.commit()
        prompt, loaded = assemble_system_prompt(
            db, project_id=project_id, user_role="owner",
            session=SimpleNamespace(loaded_skills=["long-skill"], task_state_json={}),
            agent_cfg=SimpleNamespace(system_prompt="基础人设", slug="tester", allowed_skills=[]),
            load_skill_slugs=None, context_summary="",
        )
    assert loaded == ["long-skill"]
    assert "长规范 (v2.1.0)" in prompt
    assert "已按 Token 预算裁剪" in prompt
    # 预算内正文保留到裁剪标记处，被裁剪的尾部条目不进入提示词
    assert "第0条测试规范" in prompt and "第799条测试规范" not in prompt
