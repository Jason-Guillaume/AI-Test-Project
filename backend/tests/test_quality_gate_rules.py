"""工程质量门禁规则自测：验证命名违规、超长文件、超长函数与失效豁免均能被准确拦截。"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from gate_checks import (  # noqa: E402
    classify_file_line_limit,
    compare_openapi_specs,
    validate_exceptions_registry,
    validate_formal_path_name,
    validate_python_function_lengths,
)


def test_naming_validator_rejects_forbidden_tokens_and_cjk() -> None:
    assert validate_formal_path_name("backend/tests/test_06_agent_runtime.py")
    assert validate_formal_path_name("backend/app/modules/demo/phase2_service.py")
    assert validate_formal_path_name("backend/tests/test_api_refactor.py")
    assert validate_formal_path_name("backend/alembic/versions/0002_p2_测试表.py")
    assert validate_formal_path_name("frontend/src/domains/temp/DemoPage.tsx")
    assert not validate_formal_path_name("backend/app/modules/agents/streaming.py")
    assert not validate_formal_path_name("backend/alembic/versions/create_test_cases.py")


def test_line_limit_classifier_covers_domains_and_tests() -> None:
    assert classify_file_line_limit("backend/app/modules/agents/runtime.py") == ("Python 业务文件", 400)
    assert classify_file_line_limit("backend/tests/test_agent_streaming.py") == ("Python 测试文件", 500)
    assert classify_file_line_limit("frontend/src/domains/defects/pages/DefectsPage.tsx") == ("React 页面", 300)
    assert classify_file_line_limit("frontend/src/domains/defects/components/DefectModal.tsx") == ("React 组件", 250)
    assert classify_file_line_limit("frontend/src/domains/defects/hooks/useDefectActions.ts") == ("TypeScript Hook", 200)
    assert classify_file_line_limit("frontend/src/domains/defects/api/defectsApi.ts") == ("TypeScript 业务服务", 300)


def test_function_length_validator_rejects_over_80_lines() -> None:
    body = "\n".join(["    x = 1"] * 85)
    source = f"def too_long() -> int:\n{body}\n    return x\n"
    violations = validate_python_function_lengths("backend/app/demo.py", source, max_lines=80)
    assert len(violations) == 1
    assert "too_long" in violations[0]


def test_exceptions_validator_rejects_stale_entries(tmp_path: Path) -> None:
    errors = validate_exceptions_registry(
        tmp_path,
        {
            "naming_exceptions": ["backend/alembic/versions/missing.py"],
            "loc_exceptions": {"backend/app/missing.py": "stale"},
            "function_length_exceptions": {"backend/app/missing_dir/": "stale"},
        },
    )
    assert len(errors) == 3


def test_openapi_comparison_detects_missing_and_extra_paths(tmp_path: Path) -> None:
    fe_file = tmp_path / "openapi.json"
    fe_file.write_text('{"paths": {"/api/v1/old": {"get": {}}, "/api/v1/same": {"get": {}}}}', encoding="utf-8")
    live = {"paths": {"/api/v1/new": {"post": {}}, "/api/v1/same": {"get": {}, "post": {}}}}
    diffs = compare_openapi_specs(live, fe_file)
    assert len(diffs) == 3
