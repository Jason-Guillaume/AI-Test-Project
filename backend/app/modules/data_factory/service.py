"""测试数据工厂服务门面（向后兼容 re-export）。

已按职责拆分为独立模块：
- template_service.py：安全工具白名单调用与数据模板规则 CRUD；
- pool_service.py：数据池批量造数、导入导出、前置/后置清理与参数引用解析；
- generators.py / encoding_crypto.py / io_codecs.py。
"""
from __future__ import annotations

from app.modules.data_factory.generators import generate_batch_records, generate_value
from app.modules.data_factory.pool_service import (
    DATASET_REF_PATTERN,
    cleanup_pool,
    export_pool,
    generate_pool,
    import_pool,
    list_history,
    list_pools,
    resolve_dataset_references,
)
from app.modules.data_factory.template_service import (
    create_template,
    delete_template,
    invoke_tool,
    list_templates,
    preview_template,
    update_template,
)

__all__ = ["DATASET_REF_PATTERN", "DataFactoryService", "generate_batch_records", "generate_value"]


class DataFactoryService:
    """数据工厂：安全工具调用、模板、数据集、批量造数、导入导出、参数引用与受控清理统一门面。"""

    invoke_tool = staticmethod(invoke_tool)
    list_templates = staticmethod(list_templates)
    create_template = staticmethod(create_template)
    update_template = staticmethod(update_template)
    delete_template = staticmethod(delete_template)
    preview_template = staticmethod(preview_template)
    generate_pool = staticmethod(generate_pool)
    import_pool = staticmethod(import_pool)
    export_pool = staticmethod(export_pool)
    list_pools = staticmethod(list_pools)
    cleanup_pool = staticmethod(cleanup_pool)
    resolve_dataset_references = staticmethod(resolve_dataset_references)
    list_history = staticmethod(list_history)
