"""Agent 知识检索授权范围验收：交集为空拒绝检索、受限子集、寒暄零检索、直接工具调用越权拒绝。"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.core.errors import AppError
from app.modules.agents.context_resolver import resolve_page_context
from app.modules.agents.task_context import (
    allowed_knowledge_bases,
    needs_knowledge_retrieval,
    task_knowledge_with_diagnostics,
)
from app.modules.agents.toolset_builder import _enforce_knowledge_tool_scope, role_knowledge_scope
from tests.conftest import create_admin_and_login
from tests.helpers.knowledge_fixtures import ControlledModelServer


def _task(project_id: int, team_ids: list[int] | None = None, page_context: dict[str, Any] | None = None) -> Any:
    return SimpleNamespace(
        project_id=project_id,
        page_context_json=page_context or {},
        effective_team_snapshot_json={"knowledge_base_ids": team_ids or []},
    )
def test_scope_resolution_distinguishes_unrestricted_restricted_and_denied() -> None:
    assert allowed_knowledge_bases(_task(1), {}, None) == [None]
    assert allowed_knowledge_bases(_task(1, [1, 2]), {}, [2, 3]) == [2]
    # 团队与角色白名单不相交：必须是拒绝全部，而不是“未指定”
    assert allowed_knowledge_bases(_task(1, [1]), {}, [2]) == []
    assert allowed_knowledge_bases(_task(1), {"knowledge_retrieval": "off"}, None) == []
    assert allowed_knowledge_bases(_task(1, [1, 2]), {"knowledge_scope_ids": [2, 9]}, None) == [2]
    with pytest.raises(AppError) as denied:
        allowed_knowledge_bases(_task(1, [1]), {"resolved_resources": [{"resource_type": "knowledge_base", "id": 5}]}, None)
    assert denied.value.status_code == 403
    with pytest.raises(AppError) as rejected:
        allowed_knowledge_bases(_task(1), {"rejected_ids": [{"resource_type": "knowledge_base", "id": 7}]}, None)
    assert rejected.value.status_code == 404
def test_direct_tool_call_cannot_escape_scope() -> None:
    deps = SimpleNamespace(knowledge_base_ids=(3, 4))
    kwargs: dict[str, Any] = {"query": "x", "knowledge_base_id": 9}
    with pytest.raises(AppError):
        _enforce_knowledge_tool_scope(deps, kwargs)  # type: ignore[arg-type]
    kwargs = {"query": "x"}
    _enforce_knowledge_tool_scope(deps, kwargs)  # type: ignore[arg-type]
    assert kwargs["knowledge_base_ids"] == [3, 4] and kwargs["knowledge_base_id"] is None
    for empty in ((), None):
        with pytest.raises(AppError):
            _enforce_knowledge_tool_scope(SimpleNamespace(knowledge_base_ids=empty), {"query": "x"})  # type: ignore[arg-type]
    assert role_knowledge_scope([]) == (None,) and role_knowledge_scope([5, 5]) == (5,)
def test_small_talk_skips_retrieval() -> None:
    assert not needs_knowledge_retrieval("你好！")
    assert not needs_knowledge_retrieval("  thanks ")
    assert needs_knowledge_retrieval("退款接口的幂等规则是什么")
def test_retrieval_respects_scope_and_never_falls_back(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    srv = ControlledModelServer().start()
    try:
        monkeypatch.setattr(settings, "OUTBOUND_ALLOWED_HOSTS", "127.0.0.1")
        uid, tok = create_admin_and_login(client, "kb_scope", "kb_scope@example.com")
        h = {"Authorization": f"Bearer {tok}"}
        org = client.post("/api/v1/organizations", headers=h, json={"name": "范围部", "slug": "kb-scope-org"}).json()["id"]
        pid = client.post("/api/v1/projects", headers=h, json={"organization_id": org, "name": "范围项目", "key": "KBSCOPE"}).json()["id"]
        emb = client.post(
            f"/api/v1/organizations/{org}/models", headers=h,
            json={"name": "E", "provider": "openai_compatible", "model_kind": "embedding",
                  "base_url": f"http://127.0.0.1:{srv.port}/v1", "model_id": "bge-384", "api_key": "sk"},
        ).json()
        kbs = []
        for name, content in (("退款库", "退款申请须在 3 个工作日内原路退回。"), ("鉴权库", "越权访问必须返回 404。")):
            kb = client.post(f"/api/v1/projects/{pid}/knowledge/bases", headers=h, json={"name": name, "embedding_model_id": emb["id"]}).json()
            client.post(f"/api/v1/projects/{pid}/knowledge/documents", headers=h, json={"title": name, "content": content, "knowledge_base_id": kb["id"]})
            kbs.append(kb["id"])
        auth = AuthContext(user_id=uid, username="kb_scope", is_admin=True)
        with SessionLocal() as db:
            srv.embed_call_texts.clear()
            hits, diag = task_knowledge_with_diagnostics(db, auth, _task(pid, [kbs[0]]), "退款和越权规则", agent_base_ids=[kbs[1]])
            assert hits == [] and diag["retrieval_mode"] == "denied" and srv.embed_call_texts == []
            hits, diag = task_knowledge_with_diagnostics(db, auth, _task(pid), "你好")
            assert hits == [] and diag["retrieval_mode"] == "skipped" and srv.embed_call_texts == [] and srv.rerank_calls == 0
            hits, diag = task_knowledge_with_diagnostics(db, auth, _task(pid, kbs), "退款和越权规则", agent_base_ids=[kbs[1]])
            assert hits and {h_["knowledge_base_id"] for h_ in hits} == {kbs[1]}
            assert all(h_["citation_label"] for h_ in hits)
            ctx = resolve_page_context(db, auth, pid, {"knowledge_retrieval": "restricted", "knowledge_scope_ids": [kbs[0], 99999]})
            with pytest.raises(AppError):
                task_knowledge_with_diagnostics(db, auth, _task(pid), "退款规则", page_context=ctx)
            ctx = resolve_page_context(db, auth, pid, {"knowledge_retrieval": "restricted", "knowledge_scope_ids": [kbs[0]]})
            hits, _ = task_knowledge_with_diagnostics(db, auth, _task(pid), "退款和越权规则", page_context=ctx)
            assert hits and {h_["knowledge_base_id"] for h_ in hits} == {kbs[0]}
    finally:
        srv.stop()
