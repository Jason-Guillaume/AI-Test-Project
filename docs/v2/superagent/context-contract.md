# 页面上下文绑定与服务端鉴权装配契约（Context Contract）

## 本轮整改

资产内容和版本通过服务端解析。知识库与知识文档分别使用 knowledge_base 和 knowledge_document，选中的多个知识库按团队和角色授权交集检索。

## 1. 前端 `PageContext` 提示数据结构

全项目工作空间由共享 `PageContextProvider` 维护当前页面上下文，并通过 `SuperAgentPanel` 展示、增删引用与透传至服务端：

```ts
export interface PageContextHint {
  project_id: number;
  organization_id: number;
  route: string;                  // 如 /workspace/test-cases
  resource_type: string | null;   // 如 test_case | api_definition | script | knowledge_base | defect | scenario | requirement
  resource_ids: number[];         // 当前视图打开或聚焦的资源 ID
  selected_resource_ids: number[];// 表格/树当前勾选的资源 ID
  resource_revision?: string | number | null; // 客户端观察到的版本号（用于防陈旧覆写）
  allowed_actions: string[];      // 客户端能力提示，如 ['read', 'propose_draft', 'run_test']
  context_reference?: string;     // 附加引用标识，如脚本相对路径 tests/test_orders.py:3-11
  extra_refs?: Array<{
    resource_type: string;
    resource_id?: number;
    label: string;
    revision?: string | number;
    path?: string;
  }>;
}
```

## 2. 服务端权威核验铁律（绝不轻信客户端提示）

客户端传来的 `PageContextHint` **仅作为定位提示（Hints）**，后端 `ContextResolverService.resolve_page_context()` 在装配模型上下文前必须强制执行 5 项校验：
1. **租户与项目边界复核**：忽略客户端 `organization_id` 与越权 `project_id`，一律以路径参数 `project_id` 经 `resolve_project_context(db, auth, project_id)` 推导的权威 `ProjectContext` 为准。
2. **资源归属逐条校验**：按 `resource_type` 查询对应业务表时必须带 `WHERE id IN (...) AND project_id = ctx.project_id AND deleted_at IS NULL`；任何不属于当前项目或已软删除的 ID 静默剔除并记录 `rejected_ids`，**绝不泄漏其他项目资产存在性**。
3. **版本复核（Revision Verification）**：对带版本资产（`TestCase.version`、`ApiDefinition.version`、`BusinessScenario.version`、`KnowledgeDocument.current_version`、脚本文件 `sha256`）实时读取服务端当前版本并写入 `resolved_revisions`；若与客户端提示不一致，返回 `stale_warning: true` 并附带最新版本号。
4. **操作权限收敛**：`effective_allowed_actions` 由 `ctx.effective_role`（`viewer`/`tester`/`owner`）服务端重算，客户端伪造 `allowed_actions=['commit']` 对 `viewer` 无效。
5. **按需裁剪与敏感脱敏**：仅抽取相关业务字段（标题、步骤、Schema、接口定义、代码片段），经 `app.core.redaction.redact_sensitive_data()` 脱敏并受 Token 预算限制；外部知识库/页面文本一律包裹 `UNTRUSTED_PROJECT_DATA` 边界提示，防提示词注入。

## 3. 用户可控交互契约

- 在任意业务页右侧 `SuperAgentPanel` 顶部展示「当前页面上下文 · 已授权」卡片（显示模块、选中条数、引用版本号）；
- 用户可点击「管理引用」查看当前附带的资源列表、移除任意引用、或补充引用项目内其他需求/接口/用例/知识库/历史任务；
- 用户可在同一侧栏切换既有任务会话或新建任务，切换项目时自动清空跨项目上下文。
