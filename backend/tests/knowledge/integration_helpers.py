"""知识中心 V2 生产路径集成测试共享夹具（Agent C）。"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from typing import Any

import sqlalchemy as sa
from fastapi.testclient import TestClient

from app.core.deps import AuthContext
from app.core.security import hash_password
from app.modules.knowledge.models import KnowledgeBase, KnowledgeDocument
from app.modules.knowledge.reader_models import KnowledgeSection
from app.modules.knowledge.summaries.extractor import compute_excerpt_hash
from app.modules.knowledge.summaries.model_binding import SummaryLLMError, SummaryModelBinding
from app.modules.projects.models import Project, ProjectMember
from app.modules.system.models import Organization, OrganizationMember, User

_EVIDENCE_ID_RE = re.compile(r"\[evidence_id=([A-Za-z0-9_.:-]+)\]")
_JSON_EID_RE = re.compile(r'"evidence_id"\s*:\s*"([A-Za-z0-9_.:-]+)"')
DEFAULT_TEST_PASSWORD = "Pass1234!"


def extract_evidence_ids(user_prompt: str) -> list[str]:
    """从章节或综合提示词中提取合法 evidence_id 列表。"""
    found = _EVIDENCE_ID_RE.findall(user_prompt) or _JSON_EID_RE.findall(user_prompt)
    return list(dict.fromkeys(found))


def login_headers(client: TestClient, username: str, password: str = DEFAULT_TEST_PASSWORD) -> dict[str, str]:
    """通过真实登录端点签发 Bearer Token 请求头。"""
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, f"登录失败: {resp.status_code} {resp.text}"
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def insert_chat_model(
    db: Any,
    *,
    org_id: int,
    name: str = "集成测试对话模型",
    provider: str = "test_double",
    input_price: float | None = 0.0,
    output_price: float | None = 0.0,
    pricing_status: str = "free",
    is_active: bool = True,
    is_default: bool = True,
) -> int:
    """在真实 PostgreSQL `model_configs` 中写入 chat 模型配置。"""
    res = db.execute(
        sa.text(
            """
            INSERT INTO model_configs (
                organization_id, name, provider, model_kind, base_url, model_id,
                encrypted_api_key, masked_api_key,
                supports_streaming, supports_tool_calling, supports_structured_output,
                context_window, max_output_tokens, temperature, top_p, max_tokens,
                timeout_seconds, max_retries, routing_tags,
                input_price_per_1k, output_price_per_1k, pricing_status,
                total_input_tokens, total_output_tokens, total_tokens_used,
                estimated_tokens_used, total_cost_usd, estimated_cost_usd,
                capability_probe_json, last_health_status, is_default, is_active,
                created_at, updated_at
            ) VALUES (
                :org_id, :name, :provider, 'chat', 'https://llm.example.test/v1', 'chat-v1',
                '', '未配置',
                true, true, true,
                16384, 4096, 0.2, 1.0, 2048,
                30, 0, '[]'::jsonb,
                :in_price, :out_price, :pricing_status,
                0, 0, 0,
                0, 0.0, 0.0,
                '{}'::jsonb, 'healthy', :is_def, :is_active,
                NOW(), NOW()
            ) RETURNING id
            """
        ),
        {
            "org_id": org_id,
            "name": name,
            "provider": provider,
            "in_price": input_price,
            "out_price": output_price,
            "pricing_status": pricing_status,
            "is_def": is_default,
            "is_active": is_active,
        },
    )
    db.commit()
    return int(res.scalar_one())


def seed_project_env(
    db: Any,
    *,
    slug: str,
    summary_config: dict[str, Any] | None = None,
    retrieval_config: dict[str, Any] | None = None,
    with_viewer: bool = False,
) -> dict[str, Any]:
    """构建组织、项目、tester（可选 viewer）与知识库测试环境。"""
    org = Organization(name=f"测试组织-{slug}", slug=slug)
    db.add(org)
    db.flush()
    pw = hash_password(DEFAULT_TEST_PASSWORD)
    tester = User(
        username=f"tester_{slug}",
        email=f"tester_{slug}@example.com",
        full_name="集成测试工程师",
        password_hash=pw,
        is_active=True,
        is_admin=False,
    )
    db.add(tester)
    db.flush()
    db.add(OrganizationMember(organization_id=org.id, user_id=tester.id, role="member"))
    project = Project(organization_id=org.id, name=f"知识中心项目-{slug}", key=slug[:12].upper())
    db.add(project)
    db.flush()
    db.add(ProjectMember(project_id=project.id, user_id=tester.id, role="tester"))

    viewer_info: dict[str, Any] = {}
    if with_viewer:
        viewer = User(
            username=f"viewer_{slug}",
            email=f"viewer_{slug}@example.com",
            full_name="只读成员",
            password_hash=pw,
            is_active=True,
            is_admin=False,
        )
        db.add(viewer)
        db.flush()
        db.add(OrganizationMember(organization_id=org.id, user_id=viewer.id, role="member"))
        db.add(ProjectMember(project_id=project.id, user_id=viewer.id, role="viewer"))
        viewer_info = {
            "viewer_id": viewer.id,
            "viewer_username": viewer.username,
            "viewer_auth": AuthContext(user_id=viewer.id, username=viewer.username, is_admin=False),
        }

    kb = KnowledgeBase(
        project_id=project.id,
        name=f"领域知识库-{slug}",
        category="requirement",
        summary_config_json=summary_config or {},
        retrieval_config_json=retrieval_config or {},
    )
    db.add(kb)
    db.commit()
    return {
        "org_id": org.id,
        "project_id": project.id,
        "kb_id": kb.id,
        "user_id": tester.id,
        "username": tester.username,
        "auth": AuthContext(user_id=tester.id, username=tester.username, is_admin=False),
        **viewer_info,
    }


def make_block(block_id: str, text: str, page: int = 1) -> dict[str, Any]:
    """构造单条阅读投影正文块。"""
    return {
        "block_id": block_id,
        "text": text,
        "start_offset": 0,
        "end_offset": len(text),
        "page_number": page,
        "excerpt_hash": compute_excerpt_hash(text),
        "chunk_ids": [],
    }


def add_doc_with_sections(
    db: Any,
    *,
    project_id: int,
    kb_id: int,
    title: str,
    sections: list[tuple[str, str, list[dict[str, Any]]]],
    category: str = "requirement",
    commit: bool = True,
) -> tuple[KnowledgeDocument, list[KnowledgeSection]]:
    """写入知识文档及其活跃阅读章节投影。"""
    full_text = "\n\n".join("\n".join(str(b["text"]) for b in blocks) for _, _, blocks in sections)
    doc_hash = hashlib.sha256(full_text.encode("utf-8")).hexdigest()
    doc = KnowledgeDocument(
        project_id=project_id,
        knowledge_base_id=kb_id,
        title=title,
        category=category,
        content=full_text,
        content_hash=doc_hash,
        current_version=1,
        parse_status="parsed",
        index_status="indexed",
    )
    db.add(doc)
    db.flush()
    created_secs: list[KnowledgeSection] = []
    for idx, (sec_key, sec_title, blocks) in enumerate(sections, start=1):
        sec_text = "\n".join(str(b["text"]) for b in blocks)
        sec = KnowledgeSection(
            project_id=project_id,
            knowledge_base_id=kb_id,
            document_id=doc.id,
            document_version=1,
            projection_revision="proj:v1",
            section_key=sec_key,
            title=sec_title,
            ordinal=idx,
            heading_path=f"{title} / {sec_title}",
            normalized_text=sec_text,
            blocks_json=blocks,
            content_hash=compute_excerpt_hash(sec_text),
            source_content_hash=doc_hash,
            is_active=True,
        )
        db.add(sec)
        created_secs.append(sec)
    if commit:
        db.commit()
    else:
        db.flush()
    return doc, created_secs


def bulk_add_docs(
    db: Any,
    *,
    project_id: int,
    kb_id: int,
    count: int,
    prefix: str = "规范文档",
    category: str = "requirement",
) -> list[int]:
    """高效批量写入多篇带单章节投影的文档（用于大批量范围/续跑验证）。"""
    doc_ids: list[int] = []
    for idx in range(1, count + 1):
        body = f"DOC_MARKER_{idx}：系统接口必须执行幂等校验并记录审计日志。"
        doc, _ = add_doc_with_sections(
            db,
            project_id=project_id,
            kb_id=kb_id,
            title=f"{prefix}-{idx}",
            sections=[("sec_main", "核心条款", [make_block(f"blk-{idx}", body, 1)])],
            category=category,
            commit=False,
        )
        doc_ids.append(doc.id)
    db.commit()
    return doc_ids


def make_counting_adapter(
    calls: list[dict[str, Any]],
    *,
    fail_substring: str | None = None,
    fail_category: str = "timeout",
    on_call: Callable[[int, str], None] | None = None,
    omit_usage: bool = False,
) -> Any:
    """构造确定性计数模型适配器，支持失败注入、回调钩子与缺失用量模拟。"""

    def _adapter(
        binding: SummaryModelBinding,
        _sys_prompt: str,
        user_prompt: str,
        _max_tokens: int,
        _timeout: float,
    ) -> tuple[str, dict[str, Any]]:
        call_no = len(calls) + 1
        calls.append({"call_no": call_no, "prompt_len": len(user_prompt), "prompt_head": user_prompt[:180]})
        if on_call is not None:
            on_call(call_no, user_prompt)
        if fail_substring and fail_substring in user_prompt:
            raise SummaryLLMError("模拟上游分片调用失败", failure_category=fail_category)
        eids = extract_evidence_ids(user_prompt)[:2]
        facts = [{"text": "原文已明确记录核心业务行为与校验规则。", "evidence_ids": eids[:1]}] if eids else []
        rules = [{"text": "系统必须严格执行原文约定的业务约束。", "evidence_ids": eids[-1:]}] if eids else []
        body = {
            "schema_version": 1,
            "abstract": "基于真实原文证据生成的确定性结构化摘要。",
            "source_facts": facts,
            "source_rules": rules,
        }
        usage: dict[str, Any] = (
            {"usage_reported": False, "calls": 1}
            if omit_usage
            else {
                "prompt_tokens": 120,
                "completion_tokens": 60,
                "total_tokens": 180,
                "calls": 1,
                "model_id": binding.config.model_id if binding.config else "chat-v1",
                "provider": "test_double",
            }
        )
        return json.dumps(body, ensure_ascii=False), usage

    return _adapter


def make_exec_ctx(
    job_id: int, project_id: int, *, worker_id: str, claim_token: str = "", attempt_no: int = 1
) -> Any:
    """构造真实 ExecutionContext（供断点续跑与并发围栏测试复用）。"""
    from app.modules.execution.engine import ExecutionContext, execution_engine

    return ExecutionContext(
        execution_engine, job_id, project_id, 120, 60,
        worker_id=worker_id, claim_token=claim_token, attempt_no=attempt_no,
    )


def seed_agent_routing_fixture(db: Any, *, slug: str) -> dict[str, Any]:
    """构建启用摘要路由的文档、已审批摘要、SuperAgentTask 与 WorkerRun。"""
    from sqlalchemy import select

    from app.modules.agents.models import AgentSession
    from app.modules.agents.workspace_models import SuperAgentTask, SuperAgentWorkerRun
    from app.modules.knowledge.indexing import index_document_pipeline
    from app.modules.knowledge.reader_models import KnowledgeSummary

    env = seed_project_env(
        db, slug=slug,
        summary_config={"use_summary_routing": True, "summary_trust_policy": "approved_only"},
        retrieval_config={"use_summary_routing": True, "summary_trust_policy": "approved_only"},
        with_viewer=True,
    )
    doc_text = "风控规则：大额转账必须触发动态口令校验与实时余额冻结。"
    doc = KnowledgeDocument(
        project_id=env["project_id"], knowledge_base_id=env["kb_id"], title="风控转账规范",
        category="requirement", content=doc_text, content_hash=hashlib.sha256(doc_text.encode()).hexdigest(),
        current_version=1,
    )
    db.add(doc)
    db.flush()
    index_document_pipeline(db, doc=doc, org_id=env["org_id"], user_id=env["user_id"], manage_job=False)
    db.flush()
    sec = db.scalar(select(KnowledgeSection).where(KnowledgeSection.document_id == doc.id))
    assert sec is not None
    db.add(
        KnowledgeSummary(
            project_id=env["project_id"], knowledge_base_id=env["kb_id"], scope_type="document",
            scope_key=f"doc:{doc.id}:v1", document_id=doc.id, document_version=1,
            projection_revision=sec.projection_revision, revision_number=1, is_current=True,
            input_manifest_hash="mh-approved", source_manifest_json={},
            summary_json={"schema_version": 1, "abstract": "大额转账动态口令与余额冻结规则"},
            summary_text="大额转账动态口令校验与实时余额冻结规则摘要。",
            generation_status="ready", verification_status="grounding_checked",
            review_status="approved", created_by=env["user_id"],
        )
    )
    session = AgentSession(project_id=env["project_id"], user_id=env["user_id"], title="路由验证会话")
    db.add(session)
    db.flush()
    task = SuperAgentTask(
        organization_id=env["org_id"], project_id=env["project_id"], session_id=session.id,
        created_by=env["user_id"], title="路由验证任务", goal="查询大额转账动态口令校验规则",
        page_context_json={"knowledge_scope_ids": [env["kb_id"]]},
    )
    db.add(task)
    db.flush()
    worker_run = SuperAgentWorkerRun(
        task_id=task.id, project_id=env["project_id"], plan_version=1, node_key="node_rag",
        role_template="requirement_analyst", title="检索风控规则", input_json={"query": "大额转账动态口令校验"},
    )
    db.add(worker_run)
    db.commit()
    return {
        **env, "doc_id": doc.id, "sec_id": sec.id,
        "first_blk": (sec.blocks_json or [])[0], "task": task, "worker_run": worker_run,
    }
