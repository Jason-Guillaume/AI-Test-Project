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


_DANGEROUS_MODULES = frozenset({"subprocess", "ctypes", "pty", "popen2"})
_DANGEROUS_CALLS = frozenset({"eval", "exec", "__import__", "compile", "system", "popen", "rmtree"})


def _check_dangerous_ast(tree: ast.AST) -> None:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in _DANGEROUS_MODULES:
                    raise ValueError(f"生成测试脚本禁止导入高风险模块：{alias.name}")
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[0] in _DANGEROUS_MODULES:
                raise ValueError(f"生成测试脚本禁止导入高风险模块：{node.module}")
        elif isinstance(node, ast.Call):
            fn = node.func
            fn_name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
            if fn_name in _DANGEROUS_CALLS:
                raise ValueError(f"生成测试脚本禁止调用高风险函数：{fn_name}")


def _is_constant_expr(node: ast.AST, constants: set[str]) -> bool:
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.Name):
        return node.id in constants
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_is_constant_expr(el, constants) for el in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            (k is None or _is_constant_expr(k, constants)) and _is_constant_expr(v, constants)
            for k, v in zip(node.keys, node.values, strict=False)
        )
    if isinstance(node, ast.UnaryOp):
        return _is_constant_expr(node.operand, constants)
    if isinstance(node, ast.BinOp):
        return _is_constant_expr(node.left, constants) and _is_constant_expr(node.right, constants)
    if isinstance(node, ast.Compare):
        return _is_constant_expr(node.left, constants) and all(_is_constant_expr(c, constants) for c in node.comparators)
    if isinstance(node, ast.BoolOp):
        return all(_is_constant_expr(v, constants) for v in node.values)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"len", "str", "int", "bool", "list", "dict"}:
        return all(_is_constant_expr(a, constants) for a in node.args)
    return False


def validate_script_body(code: str, rel_path: str) -> None:
    """拦截占位断言、硬编码常量比较、危险调用及未验证目标契约的脚本草稿。"""
    path = PurePosixPath(rel_path)
    if path.suffix != ".py" or path.is_absolute() or ".." in path.parts or "\\" in rel_path:
        raise ValueError("脚本必须使用工作区内的相对 Python 文件路径")
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise ValueError(f"脚本第 {exc.lineno} 行存在 Python 语法错误") from exc
    _check_dangerous_ast(tree)
    tests = [
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    ]
    if not tests or any(not _has_behavior_assertion(test) for test in tests):
        raise ValueError("每个测试函数都必须包含依赖实际运行结果的断言")
    if any("TODO" in line.upper() for line in code.splitlines() if line.lstrip().startswith("#")):
        raise ValueError("脚本存在待补充的测试行为")


def _has_behavior_assertion(test: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    constants = _constant_bound_names(test)
    found = False
    for stmt in test.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for node in ast.walk(stmt):
            if isinstance(node, ast.Assert) and not _is_constant_expr(node.test, constants):
                found = True
    return found


def _constant_bound_names(test: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    names: set[str] = set()
    for stmt in test.body:
        if isinstance(stmt, ast.Assign) and _is_constant_expr(stmt.value, names):
            names.update(target.id for target in stmt.targets if isinstance(target, ast.Name))
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None and _is_constant_expr(stmt.value, names):
            if isinstance(stmt.target, ast.Name):
                names.add(stmt.target.id)
    return names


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
