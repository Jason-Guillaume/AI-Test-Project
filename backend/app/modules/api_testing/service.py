"""接口资产管理与在线调试编排服务门面（向后兼容 re-export）。

已按职责拆分为独立模块：
- asset_service.py：接口集合与接口定义 CRUD、标签、版本历史与关联用例只读查询；
- import_service.py：多格式批量导入差异预览与确认落库；
- debug_service.py：在线接口调试执行与调试历史；
- parsers.py / template_renderer.py / assertions.py / http_executor.py / contract_runner.py。
"""
from __future__ import annotations

from app.modules.api_testing.assertions import evaluate_assertions, extract_variables
from app.modules.api_testing.asset_service import (
    create_collection,
    create_definition,
    delete_collection,
    delete_definition,
    get_definition,
    list_collections,
    list_definitions,
    update_collection,
    update_definition,
)
from app.modules.api_testing.collection_batch_service import (
    batch_delete_definitions,
    batch_move_definitions,
    clone_definition,
    get_collection_tree,
    list_definition_history,
    list_linked_test_cases,
)
from app.modules.api_testing.debug_service import debug_api, list_debug_history
from app.modules.api_testing.http_executor import send_controlled_http_request
from app.modules.api_testing.import_service import (
    export_definitions_openapi,
    import_definitions,
    preview_import,
)
from app.modules.api_testing.parsers import (
    compute_definition_hash,
    export_to_curl,
    parse_curl_command,
)
from app.modules.api_testing.template_renderer import render_template

__all__ = [
    "ApiTestingService",
    "compute_definition_hash",
    "evaluate_assertions",
    "export_to_curl",
    "extract_variables",
    "parse_curl_command",
    "render_template",
    "send_controlled_http_request",
]


class ApiTestingService:
    """接口资产、集合分组、多格式导入预览/确认、在线调试与历史管理统一门面。"""

    list_collections = staticmethod(list_collections)
    get_collection_tree = staticmethod(get_collection_tree)
    create_collection = staticmethod(create_collection)
    update_collection = staticmethod(update_collection)
    delete_collection = staticmethod(delete_collection)
    list_definitions = staticmethod(list_definitions)
    get_definition = staticmethod(get_definition)
    create_definition = staticmethod(create_definition)
    update_definition = staticmethod(update_definition)
    delete_definition = staticmethod(delete_definition)
    clone_definition = staticmethod(clone_definition)
    batch_move_definitions = staticmethod(batch_move_definitions)
    batch_delete_definitions = staticmethod(batch_delete_definitions)
    list_definition_history = staticmethod(list_definition_history)
    list_linked_test_cases = staticmethod(list_linked_test_cases)
    preview_import = staticmethod(preview_import)
    import_definitions = staticmethod(import_definitions)
    export_definitions_openapi = staticmethod(export_definitions_openapi)
    debug_api = staticmethod(debug_api)
    list_debug_history = staticmethod(list_debug_history)
