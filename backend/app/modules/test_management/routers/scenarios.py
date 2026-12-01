"""可编排业务场景管理、版本快照与执行路由。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.execution.schemas import TestRunOut
from app.modules.test_management.schemas.scenarios import (
    BusinessScenarioCreate,
    BusinessScenarioOut,
    BusinessScenarioRevisionOut,
    BusinessScenarioUpdate,
)
from app.modules.test_management.schemas.suites_plans import ExecuteRequest
from app.modules.test_management.services.scenario_service import ScenarioService

router = APIRouter(tags=["test_management"])


@router.get("/projects/{project_id}/scenarios", response_model=list[BusinessScenarioOut])
def list_scenarios(
    project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[BusinessScenarioOut]:
    return ScenarioService.list_scenarios(db, auth, project_id)


@router.post("/projects/{project_id}/scenarios", response_model=BusinessScenarioOut, status_code=status.HTTP_201_CREATED)
def create_scenario(
    project_id: int,
    body: BusinessScenarioCreate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> BusinessScenarioOut:
    return ScenarioService.create_scenario(db, auth, project_id, body)


@router.get("/projects/{project_id}/scenarios/{scenario_id}", response_model=BusinessScenarioOut)
def get_scenario(
    project_id: int, scenario_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> BusinessScenarioOut:
    return ScenarioService.get_scenario(db, auth, project_id, scenario_id)


@router.patch("/projects/{project_id}/scenarios/{scenario_id}", response_model=BusinessScenarioOut)
def update_scenario(
    project_id: int,
    scenario_id: int,
    body: BusinessScenarioUpdate,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> BusinessScenarioOut:
    return ScenarioService.update_scenario(db, auth, project_id, scenario_id, body)


@router.delete("/projects/{project_id}/scenarios/{scenario_id}")
def delete_scenario(
    project_id: int, scenario_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> dict[str, int]:
    return ScenarioService.delete_scenario(db, auth, project_id, scenario_id)


@router.get("/projects/{project_id}/scenarios/{scenario_id}/revisions", response_model=list[BusinessScenarioRevisionOut])
def list_scenario_revisions(
    project_id: int, scenario_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)
) -> list[BusinessScenarioRevisionOut]:
    return ScenarioService.list_revisions(db, auth, project_id, scenario_id)


@router.post("/projects/{project_id}/scenarios/{scenario_id}/execute", response_model=TestRunOut)
def execute_scenario(
    project_id: int,
    scenario_id: int,
    body: ExecuteRequest,
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> TestRunOut:
    return ScenarioService.execute_scenario(db, auth, project_id, scenario_id, body)
