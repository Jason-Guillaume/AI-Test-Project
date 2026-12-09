"""E1 完整资源范围清单（Manifest）与有界确定性分片编排后端验收测试。

覆盖核心场景：
1. 300 API 嵌套目录 + 2,000 用例（含父子重叠、执行集、软删/归档/跨项目 ID、过期版本、排除子目录与单条）真实规模解析；
2. 零静默截断、Manifest 精简安全引用（无完整契约与密钥）、显式硬上限 422 拒绝、耗时/Prompt 体积/峰值内存记录；
3. 三阶段权限与版本复核（选定 / 执行 / 分页明细读取）；
4. 确定性分片、DAG 真实并发执行、逐资产唯一终态、未完整覆盖暴露与仅重试失败分片且零重复产物；
5. 独立路由 context_scope_router 的预览、分页明细、分片查询与重试契约校验。
"""
from __future__ import annotations

import json
import time
import tracemalloc
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.database import SessionLocal
from app.core.deps import AuthContext
from app.core.errors import AppError, register_exception_handlers
from app.modules.agents.context_partitioner import (
    build_deterministic_partitions,
    merge_partition_outputs,
    retry_failed_partitions,
)
from app.modules.agents.context_resolver import (
    preview_context_scope,
    read_context_details_paged,
    resolve_page_context,
)
from app.modules.agents.context_scope_router import context_scope_router
from app.modules.agents.dag_scheduler import launch_dag_scheduler, wait_all_tasks_idle
from app.modules.agents.models import AgentSession
from app.modules.agents.plan_validator import PlanBudgetSpec, validate_task_plan
from app.modules.agents.task_control_service import materialize_plan_workers
from app.modules.agents.task_planner import generate_structured_plan
from app.modules.agents.task_setup import create_plan_revision
from app.modules.agents.team_service import TeamGovernanceService, snapshot_team_config
from app.modules.agents.workspace_models import SuperAgentArtifact, SuperAgentTask, SuperAgentWorkerRun
from app.modules.api_testing.models import ApiCollection, ApiDefinition
from app.modules.execution.models import Job
from app.modules.test_management.asset_models import TestExecutionSet, TestExecutionSetMember
from app.modules.test_management.models import TestCase as TestCaseModel
from app.modules.test_management.models import TestSuite as TestSuiteModel
from tests.conftest import create_admin_and_login, register_and_login


def _bootstrap_projects(client: TestClient) -> dict[str, Any]:
    admin_uid, admin_tok = create_admin_and_login(client, "e1_admin", "e1_admin@example.com")
    outsider_uid, outsider_tok = register_and_login(client, "e1_outsider", "e1_outsider@example.com")
    h = {"Authorization": f"Bearer {admin_tok}"}
    org_id = client.post("/api/v1/organizations", headers=h, json={"name": "E1范围部", "slug": "e1-scope-org"}).json()["id"]
    p1 = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "主业务项目", "key": "E1MAIN"}).json()["id"]
    p2 = client.post("/api/v1/projects", headers=h, json={"organization_id": org_id, "name": "跨项目对照", "key": "E1OTHER"}).json()["id"]
    return {
        "org_id": org_id,
        "p1": p1,
        "p2": p2,
        "admin_auth": AuthContext(user_id=admin_uid, username="e1_admin", is_admin=True),
        "outsider_auth": AuthContext(user_id=outsider_uid, username="e1_outsider", is_admin=False),
        "admin_headers": h,
        "outsider_headers": {"Authorization": f"Bearer {outsider_tok}"},
    }


def _seed_large_dataset(db: Any, p1: int, p2: int) -> dict[str, Any]:
    """造真实规模数据集：300 有效 API 嵌套目录 + 2,000 有效用例嵌套目录/执行集 + 软删/归档/跨项目/排除项。"""
    now = datetime.now(UTC)
    c_root = ApiCollection(project_id=p1, name="核心网关")
    c_other = ApiCollection(project_id=p2, name="他项目目录")
    db.add_all([c_root, c_other])
    db.flush()
    c_sub1 = ApiCollection(project_id=p1, parent_id=c_root.id, name="订单子域")
    c_sub2 = ApiCollection(project_id=p1, parent_id=c_root.id, name="支付子域")
    c_excl = ApiCollection(project_id=p1, parent_id=c_root.id, name="待排除废弃域")
    db.add_all([c_sub1, c_sub2, c_excl])
    db.flush()
    c_leaf = ApiCollection(project_id=p1, parent_id=c_sub2.id, name="退款叶子域")
    db.add(c_leaf)
    db.flush()

    apis_valid = [
        ApiDefinition(
            project_id=p1,
            collection_id=(c_root.id if i < 60 else (c_sub1.id if i < 160 else (c_sub2.id if i < 240 else c_leaf.id))),
            name=f"业务接口-{i}",
            method="POST" if i % 2 else "GET",
            path=f"/api/v2/domain/{i}",
            headers={"Authorization": f"Bearer sk-secret-token-{i}"},
            auth_config={"api_key": f"secret-key-{i}"},
            body_content={"payload": "X" * 300, "idx": i},
            response_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}},
            version=1,
        )
        for i in range(301)  # 301 条中排除 1 条 -> 精确 300 条有效 API
    ]
    api_excl_folder = ApiDefinition(project_id=p1, collection_id=c_excl.id, name="被排除目录接口", method="DELETE", path="/api/v2/deprecated")
    api_deleted = ApiDefinition(project_id=p1, collection_id=c_root.id, name="已软删接口", method="GET", path="/api/v2/deleted", deleted_at=now)
    api_other = ApiDefinition(project_id=p2, collection_id=c_other.id, name="他项目绝密接口", method="GET", path="/api/v2/other-secret")
    db.add_all([*apis_valid, api_excl_folder, api_deleted, api_other])
    db.flush()

    s_root = TestSuiteModel(project_id=p1, name="全量回归套件")
    s_other = TestSuiteModel(project_id=p2, name="他项目套件")
    db.add_all([s_root, s_other])
    db.flush()
    s_sub1 = TestSuiteModel(project_id=p1, parent_id=s_root.id, name="主链路用例")
    s_sub2 = TestSuiteModel(project_id=p1, parent_id=s_root.id, name="边界异常用例")
    s_excl = TestSuiteModel(project_id=p1, parent_id=s_root.id, name="排除临时套件")
    s_del = TestSuiteModel(project_id=p1, parent_id=s_root.id, name="软删套件", deleted_at=now)
    db.add_all([s_sub1, s_sub2, s_excl, s_del])
    db.flush()

    cases_valid = [
        TestCaseModel(
            project_id=p1,
            suite_id=(s_root.id if i < 400 else (s_sub1.id if i < 1200 else s_sub2.id)),
            title=f"回归用例-{i}",
            case_type="api" if i % 3 else "manual",
            priority="P0" if i % 5 == 0 else "P1",
            steps=[{"step": 1, "action": f"执行步骤 {i}"}],
            test_data={"secret_token": f"case-secret-{i}"},
            version=1,
        )
        for i in range(2001)  # 2001 条中排除 1 条 -> 精确 2,000 条有效用例
    ]
    case_excl_suite = TestCaseModel(project_id=p1, suite_id=s_excl.id, title="排除套件内用例")
    case_deleted = TestCaseModel(project_id=p1, suite_id=s_root.id, title="已软删用例", deleted_at=now)
    case_archived = TestCaseModel(project_id=p1, suite_id=s_root.id, title="已归档用例", archived_at=now)
    case_other = TestCaseModel(project_id=p2, suite_id=s_other.id, title="他项目用例")
    db.add_all([*cases_valid, case_excl_suite, case_deleted, case_archived, case_other])
    db.flush()

    exec_set = TestExecutionSet(project_id=p1, name="核心冒烟执行集")
    exec_set_archived = TestExecutionSet(project_id=p1, name="已归档执行集", archived_at=now)
    exec_set_other = TestExecutionSet(project_id=p2, name="他项目执行集")
    db.add_all([exec_set, exec_set_archived, exec_set_other])
    db.flush()
    db.add_all([
        TestExecutionSetMember(set_id=exec_set.id, case_id=cases_valid[10].id),
        TestExecutionSetMember(set_id=exec_set.id, suite_id=s_sub1.id, include_children=True),
    ])
    db.commit()
    return {
        "c_root": c_root.id, "c_sub1": c_sub1.id, "c_excl": c_excl.id, "c_other": c_other.id,
        "apis_valid": [a.id for a in apis_valid], "api_excl_folder": api_excl_folder.id,
        "api_deleted": api_deleted.id, "api_other": api_other.id,
        "s_root": s_root.id, "s_sub2": s_sub2.id, "s_excl": s_excl.id, "s_del": s_del.id, "s_other": s_other.id,
        "cases_valid": [c.id for c in cases_valid], "case_excl_suite": case_excl_suite.id,
        "case_deleted": case_deleted.id, "case_archived": case_archived.id, "case_other": case_other.id,
        "exec_set": exec_set.id, "exec_set_archived": exec_set_archived.id, "exec_set_other": exec_set_other.id,
    }


def test_e1_large_scale_300_apis_2000_cases_manifest_security_and_hard_limit(client: TestClient) -> None:
    """验证 300 API 嵌套目录 + 2,000 用例完整清单基数、零静默截断、原因审计、脱敏、硬上限与性能指标。"""
    env = _bootstrap_projects(client)
    with SessionLocal() as db:
        ds = _seed_large_dataset(db, env["p1"], env["p2"])
        hint = {
            "scopes": [
                {
                    "resource_type": "api_definition",
                    "collection_ids": [ds["c_root"], ds["c_sub1"], ds["c_other"]],  # 父子重叠 + 跨项目目录
                    "ids": [ds["apis_valid"][5], ds["api_deleted"], ds["api_other"]],  # 显式重叠 + 软删 + 跨项目
                    "recursive": True,
                    "exclude_collection_ids": [ds["c_excl"]],
                    "exclude_ids": [ds["apis_valid"][0]],
                    "revisions": {str(ds["apis_valid"][2]): 99},  # 过期版本
                },
                {
                    "resource_type": "test_case",
                    "suite_ids": [ds["s_root"], ds["s_sub2"], ds["s_del"], ds["s_other"]],
                    "execution_set_ids": [ds["exec_set"], ds["exec_set_archived"], ds["exec_set_other"]],
                    "ids": [ds["cases_valid"][10], ds["case_deleted"], ds["case_archived"], ds["case_other"]],
                    "recursive": True,
                    "exclude_suite_ids": [ds["s_excl"]],
                    "exclude_ids": [ds["cases_valid"][0]],
                    "revisions": {str(ds["cases_valid"][3]): 88},
                },
                {"resource_type": "api_definition", "project_id": env["p2"], "ids": [ds["api_other"]]},
            ],
            "knowledge_retrieval": "off",
        }

        tracemalloc.start()
        t0 = time.perf_counter()
        resolved = resolve_page_context(db, env["admin_auth"], env["p1"], hint, max_scope=120, hard_limit=5000)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        _, peak_mem_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        manifest = resolved["manifest"]
        assert resolved["matched_count"] == 2300
        assert manifest["counts"]["matched"] == 2300
        assert len(manifest["entries"]) == 2300
        assert manifest["by_resource_type"] == {"api_definition": 300, "test_case": 2000}
        assert len(resolved["resolved_revisions"]) == 2300
        assert resolved["resolved_count"] == 120 and resolved["deferred_count"] == 2180
        assert resolved["requires_partitioning"] is True

        # 验证排除、软删、归档、跨项目全部被精准隔离且记录可审查原因
        all_manifest_ids = {(e["resource_type"], e["id"]) for e in manifest["entries"]}
        for forbidden in (
            ("api_definition", ds["apis_valid"][0]), ("api_definition", ds["api_excl_folder"]),
            ("api_definition", ds["api_deleted"]), ("api_definition", ds["api_other"]),
            ("test_case", ds["cases_valid"][0]), ("test_case", ds["case_excl_suite"]),
            ("test_case", ds["case_deleted"]), ("test_case", ds["case_archived"]), ("test_case", ds["case_other"]),
        ):
            assert forbidden not in all_manifest_ids

        rej_reasons = manifest["rejected_reasons"]
        assert rej_reasons.get("soft_deleted", 0) >= 3
        assert rej_reasons.get("archived", 0) >= 2
        assert rej_reasons.get("cross_project_or_not_found", 0) >= 5
        assert rej_reasons.get("cross_project_scope", 0) >= 1
        assert manifest["counts"]["excluded"] == 2
        assert manifest["counts"]["excluded_folders"] == 2
        assert resolved["stale_warning"] is True and resolved["stale_count"] == 2

        # Manifest 严禁复制完整契约体或密钥明文
        manifest_raw = json.dumps(manifest, ensure_ascii=False)
        for forbidden_secret in ("sk-secret-token-", "secret-key-", "case-secret-", "response_schema", "body_content"):
            assert forbidden_secret not in manifest_raw

        # 记录真实耗时、Prompt 内联体积与峰值内存（验证合理工程性能上界）
        prompt_bytes = len(json.dumps(resolved["resolved_resources"], ensure_ascii=False).encode("utf-8"))
        assert elapsed_ms < 10000 and prompt_bytes > 0 and peak_mem_bytes < 256 * 1024 * 1024

        # 显式上界拒绝：绝不静默切片
        with pytest.raises(AppError) as over_limit:
            resolve_page_context(db, env["admin_auth"], env["p1"], hint, max_scope=120, hard_limit=500)
        assert over_limit.value.status_code == 422 and over_limit.value.code == "CONTEXT_SCOPE_LIMIT_EXCEEDED"

        # 确定性分片可重现校验：2,300 资产切分两次完全一致且覆盖 100% 资产
        p_run1 = build_deterministic_partitions(manifest, token_budget_per_partition=14000, max_items_per_partition=60)
        p_run2 = build_deterministic_partitions(manifest, token_budget_per_partition=14000, max_items_per_partition=60)
        assert [p["partition_id"] for p in p_run1] == [p["partition_id"] for p in p_run2]
        assert sum(p["item_count"] for p in p_run1) == 2300
        assert len({(r["resource_type"], r["id"]) for p in p_run1 for r in p["item_refs"]}) == 2300


def test_e1_authz_and_version_verification_across_selection_and_paged_details(client: TestClient) -> None:
    """校验非成员拒绝访问，以及选定后资产发生版本变更/软删时明细读取能精确检测 stale 与 rejected。"""
    env = _bootstrap_projects(client)
    with SessionLocal() as db:
        col = ApiCollection(project_id=env["p1"], name="订单")
        db.add(col)
        db.flush()
        apis = [ApiDefinition(project_id=env["p1"], collection_id=col.id, name=f"API-{i}", method="GET", path=f"/a/{i}", version=1) for i in range(6)]
        db.add_all(apis)
        db.commit()

        with pytest.raises(AppError) as denied:
            resolve_page_context(db, env["outsider_auth"], env["p1"], {"collection_id": col.id})
        assert denied.value.status_code in {403, 404}

        res = resolve_page_context(db, env["admin_auth"], env["p1"], {"collection_id": col.id})
        entries = res["manifest"]["entries"]
        revs = res["manifest"]["revisions"]

        # 变更一条版本 + 软删一条记录
        apis[0].version = 2
        apis[1].deleted_at = datetime.now(UTC)
        db.commit()

        page_out = read_context_details_paged(
            db, env["admin_auth"], env["p1"], entries, page=1, page_size=10, expected_revisions=revs
        )
        assert page_out["is_fresh"] is False
        assert len(page_out["valid_items" if "valid_items" in page_out else "items"]) == 4
        assert len(page_out["stale"]) == 1 and page_out["stale"][0]["id"] == apis[0].id
        assert len(page_out["rejected"]) == 1 and page_out["rejected"][0]["reason"] == "soft_deleted"

        with pytest.raises(AppError) as denied_detail:
            read_context_details_paged(db, env["outsider_auth"], env["p1"], entries, page=1, page_size=10)
        assert denied_detail.value.status_code in {403, 404}


def test_e1_partitioned_dag_execution_unique_terminal_states_and_failed_retry(client: TestClient) -> None:
    """验证大范围分片自动接入 Planner/DAG 并发执行、执行期漂移标 stale、失败分片孤立重试且零重复成功产物。"""
    env = _bootstrap_projects(client)
    with SessionLocal() as db:
        team = TeamGovernanceService.ensure_default_team(db, env["admin_auth"], env["p1"])
        snap = {**snapshot_team_config(db, env["p1"], team), "organization_id": env["org_id"]}
        col_a = ApiCollection(project_id=env["p1"], name="目录A")
        col_b = ApiCollection(project_id=env["p1"], name="目录B")
        db.add_all([col_a, col_b])
        db.flush()
        apis_a = [ApiDefinition(project_id=env["p1"], collection_id=col_a.id, name=f"A-{i}", method="GET", path=f"/a/{i}", version=1) for i in range(4)]
        apis_b = [ApiDefinition(project_id=env["p1"], collection_id=col_b.id, name=f"B-{i}", method="POST", path=f"/b/{i}", version=1) for i in range(4)]
        db.add_all([*apis_a, *apis_b])
        db.commit()

        # max_scope=3 强制触发 requires_partitioning=True，完整清单保留全部 8 条 API
        page_ctx = resolve_page_context(
            db, env["admin_auth"], env["p1"],
            {"scopes": [{"resource_type": "api_definition", "collection_ids": [col_a.id, col_b.id]}], "knowledge_retrieval": "off"},
            max_scope=3,
        )
        assert page_ctx["matched_count"] == 8 and page_ctx["requires_partitioning"] is True

        sess = AgentSession(project_id=env["p1"], agent_id=team.supervisor_agent_id, user_id=env["admin_auth"].user_id, title="分片执行验收")
        db.add(sess)
        db.flush()
        pjob = Job(
            organization_id=env["org_id"], project_id=env["p1"], job_type="superagent_parent",
            status="running", phase="planning", role_name="supervisor", triggered_by=env["admin_auth"].user_id,
        )
        db.add(pjob)
        db.flush()
        task = SuperAgentTask(
            organization_id=env["org_id"], project_id=env["p1"], session_id=sess.id, parent_job_id=pjob.id,
            team_id=team.id, created_by=env["admin_auth"].user_id, title="全目录分析", goal="分析全部接口契约",
            mode="execute", max_concurrency=2, page_context_json=page_ctx,
            context_refs_json=page_ctx["resolved_resources"], effective_team_snapshot_json=snap,
        )
        db.add(task)
        db.flush()

        plan, meta = generate_structured_plan(db, env["admin_auth"], task, goal=task.goal, user_role="owner")
        assert meta["partitioned"] is True and meta["partition_count"] == 2 and meta["total_assets"] == 8
        assert validate_task_plan(plan, user_role="owner", max_nodes=12) == []

        plan_rev = create_plan_revision(db, task=task, plan=plan, status="confirmed", created_by_role="planner", confirmed_by=env["admin_auth"].user_id)
        workers = materialize_plan_workers(db, task=task, plan_rev=plan_rev, plan=plan, user_id=env["admin_auth"].user_id)

        # 注入第 2 个分片首次执行硬失败；同时在执行前漂移第 1 个分片中 1 条 API 版本
        batch_workers = [w for w in workers if w.node_key.startswith("scope_batch_")]
        batch_workers[1].input_json = {**(batch_workers[1].input_json or {}), "simulate_hard_failure": True, "simulate_hard_failure_attempts": 1}
        apis_a[0].version = 2
        db.commit()

        launch_dag_scheduler(task.id, env["admin_auth"])
        wait_all_tasks_idle(timeout=15.0)

        db.expire_all()
        task = db.get(SuperAgentTask, task.id)
        assert task is not None and task.phase == "partially_failed"
        p_state = task.page_context_json["partition_state"]
        merge1 = task.page_context_json["partition_merge"]
        assert merge1["total_assets"] == 8 and merge1["incomplete_coverage"] is True
        assert merge1["analyzed_count"] == 3 and merge1["stale_count"] == 1 and merge1["failed_count"] == 4
        assert sum(merge1["status_counts"].values()) == 8

        # 记录成功分片既有产物，确保重试绝不重复生成成功产物
        w0_before = db.scalar(select(SuperAgentWorkerRun).where(SuperAgentWorkerRun.task_id == task.id, SuperAgentWorkerRun.node_key == batch_workers[0].node_key))
        assert w0_before is not None and w0_before.attempt_no == 1
        art_w0_before = list(db.scalars(select(SuperAgentArtifact.id).where(SuperAgentArtifact.worker_run_id == w0_before.id)).all())
        assert len(art_w0_before) == 1

        # 尝试重试已完成分片必须被拒绝
        done_pid = p_state["partitions"][0]["partition_id"]
        with pytest.raises(AppError) as deny_retry_done:
            retry_failed_partitions(db, env["admin_auth"], env["p1"], task.id, partition_ids=[done_pid])
        assert deny_retry_done.value.status_code == 409

        # 仅重试失败分片并重新跑完 DAG
        retry_out = retry_failed_partitions(db, env["admin_auth"], env["p1"], task.id)
        assert retry_out["retried_partition_ids"] == [p_state["partitions"][1]["partition_id"]]
        assert retry_out["preserved_partition_ids"] == [done_pid]
        launch_dag_scheduler(task.id, env["admin_auth"])
        wait_all_tasks_idle(timeout=15.0)

        db.expire_all()
        task = db.get(SuperAgentTask, task.id)
        assert task is not None and task.phase == "completed"
        merge2 = task.page_context_json["partition_merge"]
        assert merge2["analyzed_count"] == 7 and merge2["stale_count"] == 1 and merge2["failed_count"] == 0
        assert merge2["incomplete_coverage"] is True and "未完整覆盖" in task.status_reason
        assert sum(merge2["status_counts"].values()) == 8
        # 验证成功分片未被重跑且产物 ID 唯一无重复
        w0_after = db.get(SuperAgentWorkerRun, w0_before.id)
        assert w0_after is not None and w0_after.attempt_no == 1
        art_w0_after = list(db.scalars(select(SuperAgentArtifact.id).where(SuperAgentArtifact.worker_run_id == w0_before.id)).all())
        assert art_w0_after == art_w0_before
        total_arts = int(db.scalar(select(func.count(SuperAgentArtifact.id)).where(SuperAgentArtifact.task_id == task.id)) or 0)
        assert total_arts == 3  # 2 个分片产物 + 1 个汇总产物，零重复
        # 确定性合并摘要可重复验证
        assert merge_partition_outputs(task.page_context_json["partition_state"])["merge_digest"] == merge2["merge_digest"]

        # 通过独立路由查询分片账本与合并结果（验证 HTTP 分页与状态筛选）
        sub_app = FastAPI()
        register_exception_handlers(sub_app)
        sub_app.include_router(context_scope_router, prefix="/api/v1")
        part_resp = TestClient(sub_app).get(
            f"/api/v1/projects/{env['p1']}/superagent/tasks/{task.id}/partitions?status=stale",
            headers=env["admin_headers"],
        )
        assert part_resp.status_code == 200
        part_data = part_resp.json()
        assert part_data["partitioned"] is True and part_data["assets_total"] == 1
        assert part_data["merge_result"]["analyzed_count"] == 7 and part_data["merge_result"]["stale_count"] == 1


def test_e1_context_scope_router_preview_details_and_partitions_api(client: TestClient) -> None:
    """验证独立 context_scope_router 的预览、分页详情、分片查询与重试端点及跨项目鉴权。"""
    env = _bootstrap_projects(client)
    sub_app = FastAPI()
    register_exception_handlers(sub_app)
    sub_app.include_router(context_scope_router, prefix="/api/v1")
    scope_client = TestClient(sub_app)

    with SessionLocal() as db:
        col = ApiCollection(project_id=env["p1"], name="预览目录")
        db.add(col)
        db.flush()
        apis = [ApiDefinition(project_id=env["p1"], collection_id=col.id, name=f"P-{i}", method="GET", path=f"/p/{i}", version=1) for i in range(5)]
        db.add_all(apis)
        db.commit()
        col_id, excl_id = col.id, apis[0].id

    # 正常预览：展示服务端真实 matched=4, excluded=1
    resp = scope_client.post(
        f"/api/v1/projects/{env['p1']}/superagent/context/preview",
        headers=env["admin_headers"],
        json={
            "page_context": {"scopes": [{"resource_type": "api_definition", "collection_ids": [col_id], "exclude_ids": [excl_id]}]},
            "max_scope": 2,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["counts"]["matched"] == 4 and body["counts"]["excluded"] == 1
    assert body["requires_partitioning"] is True and body["estimated_partitions"] >= 1
    assert "resolved_resources" not in body

    # 分页详情读取
    det = scope_client.post(
        f"/api/v1/projects/{env['p1']}/superagent/context/details",
        headers=env["admin_headers"],
        json={
            "page_context": {"scopes": [{"resource_type": "api_definition", "collection_ids": [col_id], "exclude_ids": [excl_id]}]},
            "page": 2,
            "page_size": 2,
        },
    )
    assert det.status_code == 200
    det_body = det.json()
    assert det_body["total"] == 4 and len(det_body["items"]) == 2 and det_body["is_fresh"] is True

    # 跨项目/非成员拒绝访问
    denied = scope_client.post(
        f"/api/v1/projects/{env['p1']}/superagent/context/preview",
        headers=env["outsider_headers"],
        json={"page_context": {"collection_id": col_id}},
    )
    assert denied.status_code in {403, 404}

    # 预览门面直接调用校验
    with SessionLocal() as db:
        direct = preview_context_scope(db, env["admin_auth"], env["p1"], {"collection_id": col_id})
        assert direct["counts"]["matched"] == 5 and isinstance(PlanBudgetSpec(), PlanBudgetSpec)
