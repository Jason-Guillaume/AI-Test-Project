# 后端开发约定（V2 模块化单体）

1. **目录与分层**：
   - 公共底座位于 `backend/app/core/`（配置、数据库、鉴权上下文、异常处理、分页、脱敏、软删除、受控存储、防 SSRF 传输层、并行开发契约）。
   - 业务模块位于 `backend/app/modules/<domain>/`，优先保持 `models.py`、`schemas.py`、`router.py`、`service.py`；当服务超过 400 行时按业务实体拆分为 `services/<entity>_service.py`，并在 `service.py` 保留清晰导出。
   - 路由统一在 `backend/app/main.py` 挂载至 `/api/v1`。
2. **依赖边界**：
   - 严禁循环依赖；`system` 严禁依赖 `projects` 或任何业务模块；所有跨模块依赖必须遵守 `pyproject.toml` 中的 `import-linter` 契约。
   - 跨模块协作通过服务接口或 `app.core.contracts` 协议进行，不得直接跨模块写入他方 ORM 表。
3. **事务与权限**：
   - Service 层统一管理事务（`transaction_scope(db)` 或显式 `commit`），Router 层不写事务提交。
   - 平台管理员接口使用 `Depends(require_platform_admin)`；组织接口使用 `require_org_role`；项目接口使用 `resolve_project_context` / `require_project_role`。跨租户越权统一返 404，角色不足返 403。
4. **数据库与迁移**：
   - 新建迁移文件必须使用「变更动作 + 业务实体」命名（如 `add_project_member_indexes.py`），不得篡改已发布迁移。
   - 测试与迁移验证必须在独立 V2 测试库中执行，严禁连接旧生产数据库。
5. **本地检查**：
   - 在 `backend/` 使用 `.venv/bin/python`，提交前运行 `python3 ../scripts/quality_gate.py`（覆盖 Ruff、Import Linter、行数与命名检查、pytest、Alembic 升级/降级/空库初始化）。
