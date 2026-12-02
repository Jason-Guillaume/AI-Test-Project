"""Mock 管理 REST API 路由与受控项目隔离 Mock 运行期入口。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.mocking.schemas import (
    MockLogOut,
    MockRuleCreate,
    MockRuleOut,
    MockRuleTestOut,
    MockRuleTestRequest,
    MockRuleUpdate,
    MockScenarioStateOut,
)
from app.modules.mocking.service import MockingService

router = APIRouter(tags=["mocking"])


@router.get("/projects/{project_id}/mock-rules", response_model=list[MockRuleOut])
def list_mock_rules(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[MockRuleOut]:
    return MockingService.list_rules(db, auth, project_id)


@router.post("/projects/{project_id}/mock-rules", response_model=MockRuleOut, status_code=status.HTTP_201_CREATED)
def create_mock_rule(
    project_id: int,
    body: MockRuleCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> MockRuleOut:
    return MockingService.create_rule(db, auth, project_id, body.model_dump())


@router.patch("/projects/{project_id}/mock-rules/{rule_id}", response_model=MockRuleOut)
def update_mock_rule(
    project_id: int,
    rule_id: int,
    body: MockRuleUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> MockRuleOut:
    return MockingService.update_rule(db, auth, project_id, rule_id, body.model_dump(exclude_unset=True))


@router.delete("/projects/{project_id}/mock-rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_mock_rule(
    project_id: int,
    rule_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> None:
    MockingService.delete_rule(db, auth, project_id, rule_id)


@router.patch("/projects/{project_id}/mock-rules/{rule_id}/toggle", response_model=MockRuleOut)
def toggle_mock_rule(
    project_id: int,
    rule_id: int,
    enabled: bool,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> MockRuleOut:
    return MockingService.toggle_rule(db, auth, project_id, rule_id, enabled)


@router.post("/projects/{project_id}/mock-rules/{rule_id}/test", response_model=MockRuleTestOut)
def test_mock_rule(
    project_id: int,
    rule_id: int,
    body: MockRuleTestRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> MockRuleTestOut:
    return MockingService.test_rule(db, auth, project_id, rule_id, body)


@router.get("/projects/{project_id}/mock-scenarios", response_model=list[MockScenarioStateOut])
def list_mock_scenarios(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[MockScenarioStateOut]:
    return MockingService.list_scenarios(db, auth, project_id)


@router.post("/projects/{project_id}/mock-scenarios/reset")
def reset_mock_scenarios(
    project_id: int,
    scenario_name: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    reset_count = MockingService.reset_scenarios(db, auth, project_id, scenario_name=scenario_name)
    return {"reset_count": reset_count}


@router.get("/projects/{project_id}/mock-logs", response_model=list[MockLogOut])
def list_mock_logs(
    project_id: int,
    rule_id: int | None = Query(default=None),
    method: str | None = Query(default=None),
    response_status: int | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[MockLogOut]:
    rows = MockingService.list_logs(
        db, auth, project_id, rule_id=rule_id, method=method, response_status=response_status
    )
    return [MockLogOut.model_validate(item) for item in rows]


@router.delete("/projects/{project_id}/mock-logs")
def clear_mock_logs(
    project_id: int,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    deleted = MockingService.clear_logs(db, auth, project_id)
    return {"deleted": deleted}


@router.api_route(
    "/mock/{project_id}/{subpath:path}",
    methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    include_in_schema=False,
)
async def serve_mock_endpoint(project_id: int, subpath: str, request: Request, db: Session = Depends(get_db)) -> Response:
    raw_body = (await request.body()).decode("utf-8", errors="ignore")
    status_code, resp_headers, body = await MockingService.dispatch_mock_request(
        db,
        project_id=project_id,
        method=request.method,
        path=subpath,
        headers=dict(request.headers),
        query=dict(request.query_params),
        raw_body=raw_body,
    )
    if isinstance(body, (dict, list)):
        return JSONResponse(status_code=status_code, content=body, headers=resp_headers)
    return Response(status_code=status_code, content=str(body or ""), headers=resp_headers)
