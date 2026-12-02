"""模型生成的业务草稿类型及共享脚本完整性校验。"""
from __future__ import annotations

import ast
from pathlib import PurePosixPath
from typing import Generic, TypeVar

from pydantic import BaseModel, Field

from app.modules.api_testing.schemas import ApiDefinitionCreate
from app.modules.automation.schemas import PipelineCreate
from app.modules.data_factory.schemas import DataTemplateCreate
from app.modules.defects.schemas import DefectCreate
from app.modules.mocking.schemas import MockRuleCreate
from app.modules.test_management.schemas.cases import TestCaseCreate
from app.modules.test_management.schemas.points import TestPointCreate
from app.modules.test_management.schemas.requirements import TestRequirementCreate
from app.modules.test_management.schemas.scenarios import BusinessScenarioCreate

Item = TypeVar("Item", bound=BaseModel)


class WorkerAnalysis(BaseModel):
    summary: str = Field(min_length=1, max_length=12000)
    missing_input: str | None = Field(default=None, max_length=2000)


class DraftItems(WorkerAnalysis, Generic[Item]):
    items: list[Item] = Field(default_factory=list, max_length=30)


class DraftIdentity(BaseModel):
    item_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")


class CaseDraft(DraftIdentity, TestCaseCreate):
    steps: list[dict] = Field(min_length=1)
    assertions: list[dict] = Field(min_length=1)
    expected_result: str = Field(min_length=1)
    target_case_id: int | None = None
    expected_version: int | None = None
    cleanup: str = ""


def validate_script_body(code: str, rel_path: str) -> None:
    """拦截不具备实际断言的脚本草稿。执行隔离由 Runner 校验。"""
    path = PurePosixPath(rel_path)
    if path.suffix != ".py" or path.is_absolute() or ".." in path.parts or "\\" in rel_path:
        raise ValueError("脚本必须使用工作区内的相对 Python 文件路径")
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise ValueError(f"脚本第 {exc.lineno} 行存在 Python 语法错误") from exc
    tests = [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
             and node.name.startswith("test_")]
    if not tests or any(not _has_behavior_assertion(test) for test in tests):
        raise ValueError("每个测试函数都必须包含依赖实际运行结果的断言")
    if any("TODO" in line.upper() for line in code.splitlines() if line.lstrip().startswith("#")):
        raise ValueError("脚本存在待补充的测试行为")


def _has_behavior_assertion(test: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    constants = _constant_true_names(test)
    found = False
    for stmt in test.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for node in ast.walk(stmt):
            if isinstance(node, ast.Assert) and _assertion_observes_behavior(node.test, constants):
                found = True
    return found


def _constant_true_names(test: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    names: set[str] = set()
    for stmt in test.body:
        if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Constant) and stmt.value.value is True:
            names.update(target.id for target in stmt.targets if isinstance(target, ast.Name))
    return names


def _assertion_observes_behavior(test: ast.AST, constants: set[str]) -> bool:
    names = [node.id for node in ast.walk(test) if isinstance(node, ast.Name)]
    observed = any(isinstance(node, (ast.Attribute, ast.Call, ast.Subscript)) for node in ast.walk(test))
    if names and all(name in constants for name in names) and not observed:
        return False
    return bool(names or observed)


class ScriptDraft(DraftIdentity):
    rel_path: str = Field(min_length=1, max_length=400)
    code: str = Field(min_length=1, max_length=50000)


class RequirementDraft(DraftIdentity, TestRequirementCreate):
    pass


class TestPointDraft(DraftIdentity, TestPointCreate):
    pass


class ApiDraft(DraftIdentity, ApiDefinitionCreate):
    pass


class ScenarioDraft(DraftIdentity, BusinessScenarioCreate):
    pass


class MockDraft(DraftIdentity, MockRuleCreate):
    pass


class DataDraft(DraftIdentity, DataTemplateCreate):
    pass


class DefectDraft(DraftIdentity, DefectCreate):
    pass


class PipelineDraft(DraftIdentity, PipelineCreate):
    pass


class ReportDraft(DraftIdentity):
    title: str = Field(min_length=1, max_length=255)
    run_id: int = Field(gt=0)
    summary: str = Field(min_length=1)


def _draft_outputs() -> dict[str, type[WorkerAnalysis]]:
    return {
        "test_case": DraftItems[CaseDraft], "web_step": DraftItems[CaseDraft],
        "requirement": DraftItems[RequirementDraft], "test_point": DraftItems[TestPointDraft],
        "script": DraftItems[ScriptDraft], "api_definition": DraftItems[ApiDraft], "api_request": DraftItems[ApiDraft],
        "scenario_flow": DraftItems[ScenarioDraft], "mock_rule": DraftItems[MockDraft], "defect": DraftItems[DefectDraft],
        "data_template": DraftItems[DataDraft], "pipeline": DraftItems[PipelineDraft], "report": DraftItems[ReportDraft],
        "markdown": WorkerAnalysis,
    }


ARTIFACT_OUTPUTS = _draft_outputs()
