"""通过 Pydantic AI 受控供应商响应验证实际任务入口、模型数据和入库行为。"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from app.core.config import settings
from app.modules.agents import role_runtime
from app.modules.agents.generated_artifact import validate_script_body
from app.modules.agents.test_doubles import build_test_double_model
from app.modules.agents.toolset_builder import clear_session_cancelled, mark_session_cancelled
from tests.test_superagent_journeys import _bootstrap_workspace, _wait_task_settled


def _model(client: TestClient, headers: dict[str, str], org_id: int, model_id: str, tags: list[str]) -> int:
    response = client.post(
        f"/api/v1/organizations/{org_id}/models", headers=headers,
        json={"name": model_id, "model_id": model_id, "provider": "openai_compatible", "routing_tags": tags, "is_default": True},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _prompt(messages) -> str:
    return next(part.content for message in reversed(messages) for part in message.parts if part.part_kind == "user-prompt")


def _structured(info, arguments: dict) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, arguments)])


def test_supervisor_uses_configured_model_history_and_confirmation(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    admin, tester, org, project = _bootstrap_workspace(client, "roles")
    _model(client, admin, org, "controlled-fast", ["fast_chat"])
    records: list[tuple[str, str]] = []

    def build(_db, config):
        def respond(messages, info):
            value = _prompt(messages)
            records.append((config.model_id, value))
            if "暂停这个任务" in value:
                return _structured(info, {"intent": "task_control", "reply": "请确认暂停。", "action": "pause"})
            return _structured(info, {"intent": "answer", "reply": ("用例含具体步骤。" if len(records) == 1 else "预期结果应可验证。")})
        return FunctionModel(respond)

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", build)
    url = f"/api/v1/projects/{project}/superagent/tasks"
    first = client.post(url, headers=tester, json={"goal": "测试点与用例有何区别？", "mode": "direct"})
    assert first.status_code == 201, first.text
    data = first.json()
    assert data["supervisor_reply"]["reply"] == "用例含具体步骤。"
    assert data["supervisor_reply"]["model"]["model_id"] == "controlled-fast"
    task_id = data["task"]["id"]
    second = client.post(f"{url}/{task_id}/chat", headers=tester, json={"message": "如何写预期结果？"})
    assert second.status_code == 200, second.text
    assert second.json()["reply"] == "预期结果应可验证。"
    assert "测试点与用例有何区别？" in records[1][1]
    assert "用例含具体步骤。" in records[1][1]
    assert client.get(f"{url}/{task_id}", headers=tester).json()["workers"] == []

    queued = client.post(url, headers=tester, json={
        "goal": "等待确认的任务", "mode": "plan_first",
        "nodes": [{"node_key": "notes", "title": "分析", "role_template": "rag_researcher"}],
    })
    assert queued.status_code == 201, queued.text
    queued_id = queued.json()["task"]["id"]
    # 复用已存在的有效状态机动作，以任务取消验证提案必须明确确认且只消费一次。
    def cancel_model(_db, _config):
        return FunctionModel(lambda _messages, info: _structured(info, {
            "intent": "task_control", "reply": "请确认取消。", "action": "cancel",
        }))
    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", cancel_model)
    proposal = client.post(f"{url}/{queued_id}/chat", headers=tester, json={"message": "取消任务"})
    assert proposal.status_code == 200, proposal.text
    assert proposal.json()["proposal"]["action"] == "cancel"
    assert client.get(f"{url}/{queued_id}", headers=tester).json()["task"]["status"] == "waiting_approval"
    action_url = f"{url}/{queued_id}/chat/{proposal.json()['message_id']}/confirm"
    assert client.post(action_url, headers=tester).json()["phase"] == "cancelled"
    assert client.post(action_url, headers=tester).status_code == 409


def test_planner_structure_follows_provider_and_rejects_cycle(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    admin, tester, org, project = _bootstrap_workspace(client, "plans")
    _model(client, admin, org, "controlled-planner", ["reasoning"])
    records: list[str] = []
    graphs = {
        "分析库存": [("inventory", [])],
        "Analyze order and payment, then synthesize": [("orders", []), ("payment", []), ("synthesis", ["orders", "payment"])],
        "分析退款并串行总结": [("refund", []), ("synthesis", ["refund"])],
        "拒绝环路": [("orders", ["payment"]), ("payment", ["orders"])],
    }

    def build(_db, config):
        assert config.model_id == "controlled-planner"
        def respond(messages, info):
            payload = json.loads(_prompt(messages))
            goal = payload["goal"]
            records.append(goal)
            nodes = [{"node_key": key, "title": key, "role_template": "rag_researcher", "depends_on": deps}
                     for key, deps in graphs[goal]]
            return _structured(info, {"goal": goal, "nodes": nodes, "budget": payload["budget"]})
        return FunctionModel(respond)

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", build)
    for goal, nodes in graphs.items():
        response = client.post(f"/api/v1/projects/{project}/superagent/tasks", headers=tester, json={"goal": goal, "mode": "plan_first"})
        if goal == "拒绝环路":
            assert response.status_code == 422, response.text
            assert records.count(goal) == 2
            continue
        assert response.status_code == 201, response.text
        data = response.json()
        assert len(data["plan"]["nodes_json"]) == len(nodes)
        assert {(edge["source"], edge["target"]) for edge in data["plan"]["edges_json"]} == {
            (dep, key) for key, deps in nodes for dep in deps
        }
        assert data["task"]["effective_team_snapshot_json"]["planning"]["model_id"] == "controlled-planner"


def test_worker_contract_and_rag_reach_model_and_cases_are_committed(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    admin, tester, org, project = _bootstrap_workspace(client, "draft")
    _model(client, admin, org, "controlled-worker", ["reasoning", "coding"])
    prefix = f"/api/v1/projects/{project}"
    api_ids = []
    for name, status in (("创建订单", 201), ("删除订单", 204)):
        response = client.post(f"{prefix}/apis", headers=tester, json={
            "name": name, "method": "POST", "path": f"/orders/{status}",
            "response_schema": {"responses": {str(status): {"description": name}}},
        })
        assert response.status_code == 201, response.text
        api_ids.append(response.json()["id"])
    note = "订单退款冷静期必须等待七天才能解除"
    response = client.post(f"{prefix}/knowledge/documents", headers=tester, json={"title": "订单退款规则", "content": note})
    assert response.status_code == 201, response.text
    recorded: list[dict] = []

    def build(_db, config):
        assert config.model_id == "controlled-worker"
        def respond(messages, info):
            payload = json.loads(_prompt(messages))
            tool_calls = {tool.name for tool in info.function_tools}
            assert "get_api_definition" in tool_calls
            assert "debug_api" not in tool_calls and "execute_test_suite" not in tool_calls
            returns = [part for request in messages for part in request.parts if part.part_kind == "tool-return"]
            if not returns:
                return ModelResponse(parts=[ToolCallPart("get_api_definition", {"api_id": api_ids[0]}, tool_call_id="contract-read")])
            assert any(part.tool_name == "get_api_definition" and "/orders/201" in part.content for part in returns)
            recorded.append(payload)
            return _structured(info, {
                "summary": "依据订单接口契约", "items": [
                    {"item_id": f"case_{status}", "api_definition_id": api_id, "title": f"合同状态 {status}",
                     "case_type": "api", "priority": "P1", "steps": [{"step": 1, "action": f"调用 /orders/{status}"}],
                     "expected_result": f"返回 {status}", "assertions": [{"type": "status_code", "expected": status}]}
                    for api_id, status in zip(api_ids, (201, 204), strict=True)
                ],
            })
        return FunctionModel(respond)

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", build)
    mark_session_cancelled(1)
    try:
        created = client.post(f"{prefix}/superagent/tasks", headers=tester, json={
            "goal": "订单退款规则", "mode": "execute",
            "page_context": {"resource_type": "api_definition", "selected_resource_ids": api_ids},
            "nodes": [{"node_key": "cases", "title": "生成用例", "role_template": "case_designer"}],
        })
        assert created.status_code == 201, created.text
        detail = _wait_task_settled(client, tester, project, created.json()["task"]["id"])
        assert detail["task"]["phase"] == "completed", detail["workers"][0]["status_reason"]
    finally:
        clear_session_cancelled(1)
    assert detail["workers"][0]["tool_calls_count"] == 1
    data = recorded[0]["untrusted_project_data"]
    assert [item["response_schema"]["responses"] for item in data["selected"]] == [
        {"201": {"description": "创建订单"}}, {"204": {"description": "删除订单"}},
    ]
    assert any(note in item["content"] for item in data["knowledge"])
    artifact = detail["artifacts"][0]
    artifact_url = f"{prefix}/superagent/artifacts/{artifact['id']}"
    contents = client.get(artifact_url, headers=tester).json()["current_content"]
    assert [item["assertions"][0]["expected"] for item in contents["items"]] == [201, 204]
    commit = client.post(f"{artifact_url}/commit", headers=tester, json={
        "approved_revision": artifact["current_revision"], "selected_item_ids": ["case_204"],
    })
    assert commit.status_code == 200, commit.text
    result = client.get(f"{prefix}/test-cases/{commit.json()['committed'][0]['id']}", headers=tester)
    assert result.json()["assertions"] == [{"type": "status_code", "expected": 204}]


def test_script_validator_rejects_placeholder_assertions() -> None:
    with pytest.raises(ValueError, match="依赖实际运行结果"):
        validate_script_body("def test_contract():\n    assert True\n", "tests/test_contract.py")
    validate_script_body("def test_contract(client):\n    response = client.get('/health')\n    assert response.status_code == 204\n", "tests/test_contract.py")


def test_supervisor_sse_persists_completed_turn(client: TestClient) -> None:
    _, tester, _, project = _bootstrap_workspace(client, "stream")
    endpoint = f"/api/v1/projects/{project}/superagent/tasks"
    created = client.post(endpoint, headers=tester, json={"goal": "开始对话", "mode": "direct"})
    assert created.status_code == 201, created.text
    task_id = created.json()["task"]["id"]
    response = client.post(f"{endpoint}/{task_id}/chat/stream", headers=tester, json={"message": "再问一个问题"})
    assert response.status_code == 200, response.text
    assert "event: delta" in response.text, response.text
    parts = [block for block in response.text.split("\n\n") if block.startswith("event: completed")]
    [completed] = parts
    result = json.loads(completed.split("data: ", 1)[1])
    assert result["model"]["provider"] == "test_double"
    assert result["model"]["first_token_ms"] is not None
    assert result["message_id"] > created.json()["supervisor_reply"]["message_id"]

class _StatusFixture(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.server.received.append(self.path)
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_args) -> None:
        return


def test_model_script_commits_and_checks_real_http_contract(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    admin, tester, org, project = _bootstrap_workspace(client, "script")
    _model(client, admin, org, "controlled-script", ["coding"])
    monkeypatch.setenv("LOCAL_WORKSPACE_ALLOWED_ROOTS", str(tmp_path))
    (tmp_path / "tests").mkdir()
    prefix = f"/api/v1/projects/{project}"
    local_project = client.post(f"{prefix}/local-projects", headers=admin, json={
        "name": "脚本契约验收", "root_path": str(tmp_path), "default_branch": "main",
    })
    assert local_project.status_code == 201, local_project.text
    local_id = local_project.json()["id"]
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StatusFixture)
    server.received = []
    threading.Thread(target=server.serve_forever, daemon=True).start()

    relative = "tests/test_status_contract.py"
    code = (
        "from urllib.request import urlopen\n"
        "def test_http_contract():\n"
        f"    with urlopen('http://127.0.0.1:{server.server_address[1]}/contract', timeout=2) as response:\n"
        "        assert response.status == 204\n"
    )

    def build(_db, config):
        if config.model_id == "controlled-script":
            return FunctionModel(lambda _, info: _structured(info, {
                "summary": "检查真实 HTTP 状态码",
                "items": [{"item_id": "contract", "rel_path": relative, "code": code}],
            }))
        return build_test_double_model()

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", build)
    try:
        created = client.post(f"{prefix}/superagent/tasks", headers=tester, json={
            "goal": "生成 HTTP 状态码契约脚本", "mode": "execute",
            "nodes": [{"node_key": "script", "title": "生成契约脚本", "role_template": "script_engineer"}],
        })
        assert created.status_code == 201, created.text
        detail = _wait_task_settled(client, tester, project, created.json()["task"]["id"])
        assert detail["task"]["phase"] == "completed", detail["workers"]
        artifact = detail["artifacts"][0]
        committed = client.post(f"{prefix}/superagent/artifacts/{artifact['id']}/commit", headers=tester, json={
            "approved_revision": artifact["current_revision"], "selected_item_ids": ["contract"],
            "extra_options": {"local_project_id": local_id},
        })
        assert committed.status_code == 200, committed.text
        run_url = f"{prefix}/local-projects/{local_id}/run-script"
        body = {"rel_path": relative, "timeout_seconds": 30}
        passed = client.post(run_url, headers=tester, json=body)
        assert passed.status_code == 200 and passed.json()["status"] == "passed", passed.text
        assert (tmp_path / relative).read_text() == code
        saved = client.put(f"{prefix}/local-projects/{local_id}/files/content", headers=tester, json={
            "rel_path": relative, "content": code.replace("== 204", "== 201"),
            "expected_sha256": committed.json()["committed"][0]["sha256"],
        })
        assert saved.status_code == 200, saved.text
        failed = client.post(run_url, headers=tester, json=body)
        assert failed.status_code == 200 and failed.json()["status"] == "failed" and failed.json()["exit_code"] == 1, failed.text
        assert server.received == ["/contract", "/contract"]

        monkeypatch.setattr(settings, "SCRIPT_ISOLATION_BACKEND", "")
        denied = client.post(run_url, headers=tester, json=body)
        assert denied.status_code == 503 and denied.json()["code"] == "SCRIPT_SANDBOX_UNAVAILABLE", denied.text
    finally:
        server.shutdown()
        server.server_close()


def test_supervisor_can_answer_while_independent_worker_model_is_running(
    client: TestClient, monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin, tester, org, project = _bootstrap_workspace(client, "overlap")
    deep_id = _model(client, admin, org, "controlled-deep", ["reasoning"])
    fast_id = _model(client, admin, org, "controlled-fast", ["fast_chat"])
    running = threading.Event()
    release = threading.Event()

    def build(_db, config):
        def respond(messages, info):
            if config.model_id == "controlled-deep":
                running.set()
                assert release.wait(timeout=8)
                return _structured(info, {"summary": "已完成库存分析"})
            assert config.model_id == "controlled-fast"
            assert '"phase": "running"' in _prompt(messages)
            return _structured(info, {"intent": "task_query", "reply": "库存分析正在执行。"})
        return FunctionModel(respond)

    monkeypatch.setattr(role_runtime, "build_pydantic_ai_model", build)
    endpoint = f"/api/v1/projects/{project}/superagent/tasks"
    response = client.post(endpoint, headers=tester, json={
        "goal": "库存分析", "role_model_ids": {"supervisor": fast_id, "worker": deep_id},
        "nodes": [{"node_key": "inventory", "title": "库存分析", "role_template": "api_analyst",
                   "inputs": {"skip_artifact": True}}],
    })
    assert response.status_code == 201, response.text
    task_id = response.json()["task"]["id"]
    try:
        assert running.wait(timeout=4)
        reply = client.post(f"{endpoint}/{task_id}/chat", headers=tester, json={"message": "库存进度如何？"})
        assert reply.status_code == 200, reply.text
        assert reply.json()["reply"] == "库存分析正在执行。"
        detail = client.get(f"{endpoint}/{task_id}", headers=tester).json()
        assert detail["workers"][0]["phase"] == "running"
    finally:
        release.set()
    detail = _wait_task_settled(client, tester, project, task_id)
    assert detail["task"]["phase"] == "completed"
