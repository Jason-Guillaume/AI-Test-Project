"""Mock 管理 REST API 路由与受控 Mock 响应入口。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.mocking.service import MockingService

router = APIRouter(tags=["mocking"])


class MockRuleCreate(BaseModel):
    environment_id: int | None = None
    name: str = Field(..., min_length=1, max_length=160)
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    path_pattern: str = Field(..., min_length=1, max_length=500)
    match_headers: dict[str, str] = Field(default_factory=dict)
    match_query: dict[str, str] = Field(default_factory=dict)
    response_status: int = Field(default=200, ge=100, le=599)
    response_headers: dict[str, str] = Field(default_factory=dict)
    response_body: Any = None
    delay_ms: int = Field(default=0, ge=0, le=10000)
    scenario_name: str | None = None
    required_state: str | None = None
    next_state: str | None = None
    enabled: bool = True


class MockRuleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    environment_id: int | None = None
    name: str
    method: str
    path_pattern: str
    response_status: int
    delay_ms: int
    scenario_name: str | None = None
    wiremock_stub_id: str | None = None
    enabled: bool
    created_at: datetime


class MockLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    rule_id: int | None = None
    method: str
    path: str
    response_status: int
    created_at: datetime


@router.get("/projects/{project_id}/mock-rules", response_model=list[MockRuleOut])
def list_mock_rules(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[MockRuleOut]:
    return [MockRuleOut.model_validate(r) for r in MockingService.list_rules(db, auth, project_id)]


@router.post("/projects/{project_id}/mock-rules", response_model=MockRuleOut, status_code=status.HTTP_201_CREATED)
def create_mock_rule(project_id: int, body: MockRuleCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> MockRuleOut:
    return MockRuleOut.model_validate(MockingService.create_rule(db, auth, project_id, body.model_dump()))


@router.patch("/projects/{project_id}/mock-rules/{rule_id}/toggle", response_model=MockRuleOut)
def toggle_mock_rule(project_id: int, rule_id: int, enabled: bool, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> MockRuleOut:
    return MockRuleOut.model_validate(MockingService.toggle_rule(db, auth, project_id, rule_id, enabled))


@router.get("/projects/{project_id}/mock-logs", response_model=list[MockLogOut])
def list_mock_logs(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[MockLogOut]:
    return [MockLogOut.model_validate(log_item) for log_item in MockingService.list_logs(db, auth, project_id)]


@router.api_route("/mock/{project_id}/{subpath:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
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
