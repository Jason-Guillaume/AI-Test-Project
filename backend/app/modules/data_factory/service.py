"""测试数据工厂服务门面（向后兼容 re-export）。

已按职责拆分为独立模块：
- template_service.py：安全工具白名单调用与数据模板规则 CRUD；
- pool_service.py：数据池批量造数、导入导出、前置/后置清理与参数引用解析；
- generators.py / encoding_crypto.py / io_codecs.py。
"""
from __future__ import annotations

import copy

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.modules.data_factory import binding_service
from app.modules.data_factory.generators import generate_batch_records, generate_value
from app.modules.data_factory.models import DataTemplate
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
from app.modules.system.service import record_audit

__all__ = ["DATASET_REF_PATTERN", "DataFactoryService", "generate_batch_records", "generate_value"]


class DataFactoryService:
    """数据工厂：安全工具调用、模板、数据集、批量造数、导入导出、参数引用与受控清理统一门面。"""

    invoke_tool = staticmethod(invoke_tool)
    list_templates = staticmethod(list_templates)
    create_template = staticmethod(create_template)
    update_template = staticmethod(update_template)
    delete_template = staticmethod(delete_template)
    preview_template = staticmethod(preview_template)

    @staticmethod
    def clone_template(
        db: Session, auth: AuthContext, project_id: int, template_id: int, *, new_name: str | None = None
    ) -> DataTemplate:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        src = db.scalar(select(DataTemplate).where(DataTemplate.id == template_id, DataTemplate.project_id == project_id))
        if src is None:
            raise AppError(404, "TEMPLATE_NOT_FOUND", "数据模板不存在")
        cloned = DataTemplate(
            project_id=project_id,
            name=(new_name or f"{src.name} 副本").strip()[:160],
            description=src.description,
            schema_spec=copy.deepcopy(src.schema_spec or {}),
            cleanup_config=copy.deepcopy(src.cleanup_config or {}),
            created_by=auth.user_id,
        )
        db.add(cloned)
        db.flush()
        record_audit(
            db, action="data_factory.template.clone", resource_type="data_template", resource_id=cloned.id,
            summary=f"克隆数据模板：{src.name} -> {cloned.name}",
            actor_user_id=auth.user_id, actor_username=auth.username, organization_id=org_id, project_id=project_id,
        )
        db.commit()
        db.refresh(cloned)
        return cloned
    generate_pool = staticmethod(generate_pool)
    import_pool = staticmethod(import_pool)
    export_pool = staticmethod(export_pool)
    list_pools = staticmethod(list_pools)
    cleanup_pool = staticmethod(cleanup_pool)
    resolve_dataset_references = staticmethod(resolve_dataset_references)
    list_history = staticmethod(list_history)
    list_bindings = staticmethod(binding_service.list_bindings)
    create_binding = staticmethod(binding_service.create_binding)
    delete_binding = staticmethod(binding_service.delete_binding)
