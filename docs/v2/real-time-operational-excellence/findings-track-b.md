# Track B (B0–B7) Audit Findings & Wave 2/3 Ownership Split

> **Branch**: `feature/v2-realtime-operational-excellence`
> **Audit Type**: Static source audit (runtime E2E journeys `NOT TESTED` in Wave 1).
> **Guardrails**: Do NOT restore retired test plans, standalone audit logs, model pricing, or token quotas. All schema changes require regenerating `frontend/openapi.json` and `frontend/src/shared/api/schema.d.ts` (`npm run gen:api`).

---

## 1. Source-Confirmed Gaps by Workstream (B1–B7)

### B1: Admin AI Governance Lifecycle (`Models`, `MCP`, `Skills`, `Tools`, `Agents`, `Teams`)
- **[P0] Models CRUD, Key Rotation, Probes & References**:
  - `frontend/src/domains/admin-ai/api/adminAiApi.ts:84-91` only exposes `listModels`, `createModel`, and `testModel`. `PATCH /organizations/{organization_id}/models/{model_id}` exists at `backend/app/modules/agents/models_router.py:95-105` (`ModelCenterService.update_model` at `model_center.py:213-245`), but is not wired in `adminAiApi.ts` or `ModelsManagementPage.tsx`.
  - `frontend/src/domains/admin-ai/pages/ModelsManagementPage.tsx:69-70` still submits `input_price_per_1k: 0, output_price_per_1k: 0` on create (must remove pricing/quota fields from UI payloads).
  - `backend/app/modules/agents/models_router.py:70-128` lacks: (a) `DELETE` / archive endpoint for models & providers, (b) `references` endpoint returning dependent `AgentConfig` / `AgentTeam` / `KnowledgeBase` counts before disable/archive, (c) separate capability probe modes (`connectivity`, `streaming`, `tool_calling`, `structured_output`) vs single `/test` call, and (d) explicit write-only `rotate-key` / masked secret update UX.
- **[P0] MCP Server Edit, Delete, Discovery Diff & Tool Debug**:
  - `frontend/src/domains/admin-ai/pages/McpManagementPage.tsx:28-221` only has Create (`createOpen`), `discoverMcp`, `toggleServer`, and `toggleTool`. `PATCH /projects/{project_id}/mcp-servers/{server_id}` exists at `backend/app/modules/agents/governance_router.py:176-186`, but there is no Edit modal in `McpManagementPage.tsx`.
  - `backend/app/modules/agents/governance_router.py:157-209` lacks `DELETE /projects/{project_id}/mcp-servers/{server_id}` (or archive), lacks discovery diff (`added_tools`, `removed_tools`, `unchanged_tools`), and lacks an MCP tool debug/test-call endpoint.
- **[P0] Skills Bundle Import/Export, Preview, Conflicts & Delete**:
  - `backend/app/modules/agents/governance_router.py:140-154` exposes `GET /projects/{project_id}/skills/export` and `POST /projects/{project_id}/skills/import`, but neither is wired in `frontend/src/domains/admin-ai/api/adminAiApi.ts:123-135` or `frontend/src/domains/admin-ai/pages/SkillsManagementPage.tsx`.
  - `SkillsManagementPage.tsx:197-203` only supports `importLocalSkills` (repo sync) and manual modal create/edit; lacks drag/drop `.md`/`.json`/`.zip` import, validation preview, version conflict handling (`skip`/`overwrite`), and delete/archive.
  - `backend/app/modules/agents/team_router.py:202-220` has `list_skill_revisions` and `rollback_skill`, but lacks `POST /projects/{project_id}/skills/{skill_id}/revisions` (publish) and `DELETE /projects/{project_id}/skills/{skill_id}` in `governance_router.py`.
- **[P0] Tool Execution Logs Server Pagination & Filters**:
  - `frontend/src/domains/admin-ai/pages/ToolsManagementPage.tsx:38,218` calls `adminAiApi.listToolLogs(activePid, 80)` and paginates client-side (`pageSize: 12`).
  - `backend/app/modules/agents/governance_router.py:86-100` `GET /projects/{project_id}/tool-logs` only accepts `limit: int = Query(default=50, ge=1, le=200)` and returns `list[ToolExecutionLogOut]` with no `total`, `page`, `page_size`, or filter params (`tool_name`, `status`, `tool_source`, `trace_id`).
- **[P1] Agent & Team Dependency Summaries**:
  - `AgentsManagementPage.tsx` and `TeamsManagementPage.tsx` lack dependency/reference summaries (e.g., which teams reference an agent, or which conversations/tasks reference a team) and pre-delete impact warnings.

### B2: Safe API Matching & Association
- **[P0] Pre-Filtered Index Defeats Ambiguity Detection**:
  - `backend/app/modules/test_management/services/api_case_matcher.py:141-151` `ApiDefinitionMatcher.from_db(db, project_id, api_definition_id=...)` applies `stmt.where(ApiDefinition.id == api_definition_id)` *before* building the matcher index. When scanning for a single API (`api_case_matcher.py:273`), competing APIs in the project are excluded from the index, defeating ambiguity detection (`len(hits) > 1` / `len(matched_by_id) > 1`). Must index ALL non-deleted project APIs first, then filter matched results to the requested `api_definition_id`.
- **[P0] Lossy Case & Trailing-Slash Normalization**:
  - `backend/app/modules/test_management/services/api_case_matcher.py:51-63` `normalize_api_path` strips trailing slashes (`text.rstrip("/")`) and lowercases (`return text.lower()`), collapsing distinct routes like `/users/{id}` vs `/users/{id}/` or `/v1/Users` vs `/v1/users`. Must preserve case-sensitive and trailing-slash route identity for exact matching, only using normalized/parameterized forms as lower-priority fallback tiers.
- **[P0] Missing Preview Evidence Tiers, Digest Lock & Safe Defaults**:
  - `frontend/src/domains/api-testing/components/ApiLinkedCasesPanel.tsx:66-73` immediately executes `autoBindApis` with `set_case_type_api: true` behind a `Popconfirm`, overwriting manual `case_type` by default without previewing evidence tiers, competing candidates, or ambiguity items.
  - `api_case_matcher.py:262-327` lacks a `preview` mode returning candidate match tiers, competing candidates, and a `preview_digest` / revision lock for confirmation, and lacks bidirectional unbind/rebind endpoints.

### B3: Import / Export Compatibility
- **[P0] Shared Header Row & Merged Headers Across Multi-Sheet XLSX**:
  - `backend/app/modules/test_management/services/xlsx_sheet_reader.py:164-194` `read_sheets` passes a single `header_row: int | None` to all selected sheets and `merge_headers` / `merge_sample_values` flattens all sheets into one shared header list. Sheets with different header row offsets or column names cannot be mapped per sheet.
- **[P0] Single-File Import & Missing Preview Digest Lock**:
  - `frontend/src/domains/test-management/components/TestCaseImportModal.tsx:52,191` sets `multiple={false}` (`activeFile = files[0]?.file ?? null`) with no multi-file queue status.
  - `TestCaseImportModal.tsx:128-138` calls `confirmImportCases` without a `preview_digest` lock verifying the uploaded file, sheet mappings, and options match the previewed state.
- **[P1] Portable API Link Round-Trip**:
  - `backend/app/modules/test_management/services/native_workbook.py:38-55` `NATIVE_CASE_HEADERS` includes `requirement_key` and `test_point_title`, but omits portable API identity columns (`api_method`, `api_path`) for lossless round-trip API association across projects.
  - Note: CSV BOM (`utf-8-sig`), GB18030 fallback (`import_parser_service.py:124-126`), CSV formula sanitization (`native_workbook.py:119-125`), and XLSX plain-text cell formatting (`native_workbook.py:128-134`) are already implemented and must be preserved.

### B4–B6: Operational Workflows (`Web`, `Data Factory`, `Mock`, `Security`, `Pipelines/Scripts`)
- **[P1] Web Testing (`WebTestingPage.tsx` & `web_testing/router.py`)**:
  - `WebTestingPage.tsx:125-153` only renders `删除` for Page Objects even though `PATCH /projects/{project_id}/web-pages/{page_id}` exists (`web_testing/router.py:61`). Auth profiles lack Edit (`web_testing/router.py:83-105` also lacks `PATCH`). Execution tab (`stepsJson` state at `WebTestingPage.tsx:29`) lacks unsaved-state warning, saved suite/script CRUD/clone, run cancel button (`router.py:145`), and runtime status banner (`router.py:29`).
- **[P1] Security Testing (`SecurityTestingPage.tsx` & `security_testing/router.py`)**:
  - `SecurityTestingPage.tsx:134-160` lacks Edit (`PATCH /security-scans/{config_id}` exists at `router.py:58`), active-scan approval action (`router.py:82`), run cancel (`router.py:106`), and engine availability banner (`router.py:28`).
- **[P1] Data Factory (`DataFactoryPage.tsx` & `data_factory/router.py`)**:
  - `DataFactoryPage.tsx` does not wire template Edit/Delete (`router.py:69,82`), pool Import/Export (`router.py:145,166`), or generation History (`router.py:202`), and lacks template clone.
- **[P2] Mock Service (`MockServicePage.tsx` & `mocking/router.py`)**:
  - `mock-scenarios` (`router.py:86-95`) not wired in `MockServicePage.tsx`; `mock-logs` (`router.py:106`) lacks server pagination/filters.

### B7: Server Pagination & Client-Truncated Lists
- **[P0] `MyTasksPage.tsx` Hardcoded 100/50 Caps**:
  - `frontend/src/domains/agent-workbench/pages/MyTasksPage.tsx:64` calls `superagentApi.listTasks(projectId, { limit: 100, execution_only: true })` and filters/paginates client-side (`98-102, 150`). `backend/app/modules/agents/superagent_router.py:43-51` lacks `page`, `page_size`, `total`, `keyword`, `mine`, `sort_by`, `sort_order`.
  - `MyTasksPage.tsx:70` calls `GET /projects/${projectId}/jobs` with hardcoded `{ page: 1, page_size: 50 }`, discarding `total` and paginating client-side (`215`).
- **[P0] Conversation History List 100-Item Cap**:
  - `backend/app/modules/agents/conversation_router.py:134-143` `GET /projects/{project_id}/superagent/conversations` caps `limit: int = Query(default=50, ge=1, le=100)` and returns `list[dict]` without `total` or `page`/`cursor` pagination.
- **[P0] Tool Logs 80-Item Cap**:
  - `ToolsManagementPage.tsx:38` & `governance_router.py:86-100` (see B1 above).
- **[P2] Other `limit`-Capped Endpoints**:
  - `superagent_router.py:205` (human requests `limit<=500`), `automation/ci_delivery_router.py:103,175` (`limit<=100/200`), `automation/script_router.py:118` (`limit<=200`), `reports/router.py:72` (`limit<=100`).

---

## 2. Recommended Non-Overlapping File Ownership Split (Wave 2 & Wave 3)

### Wave 2: Backend Authors (Track B)
1. **`author-b-match-import`** (Owns `test_management` matching & import/export):
   - `backend/app/modules/test_management/services/api_case_matcher.py`
   - `backend/app/modules/test_management/services/xlsx_sheet_reader.py`
   - `backend/app/modules/test_management/services/import_parser_service.py`
   - `backend/app/modules/test_management/services/import_confirm_service.py`
   - `backend/app/modules/test_management/services/export_service.py`
   - `backend/app/modules/test_management/services/native_workbook.py`
   - `backend/app/modules/test_management/schemas/cases.py`
   - `backend/app/modules/test_management/routers/cases.py`
   - Matching tests under `backend/tests/test_management/`
2. **`author-b-mgmt-be`** (Owns B1 Admin AI governance & B4–B7 operational/pagination endpoints):
   - `backend/app/modules/agents/models_router.py`, `model_center.py`, `model_probe.py`
   - `backend/app/modules/agents/governance_router.py`, `mcp_manager.py`, `skill_manager.py`
   - `backend/app/modules/agents/team_router.py`, `team_service.py`
   - `backend/app/modules/agents/superagent_router.py`, `conversation_router.py`, `conversation_paging.py` (coordinate with Track A if touching `conversation_router.py`)
   - `backend/app/modules/web_testing/router.py`, `backend/app/modules/mocking/router.py`, `backend/app/modules/data_factory/router.py`, `backend/app/modules/security_testing/router.py`
   - Matching tests under `backend/tests/agents/` and `backend/tests/`

### Wave 3: Frontend Authors (Track B)
1. **`author-b-admin-fe`** (Owns B1 Admin AI pages + tool logs pagination):
   - `frontend/src/domains/admin-ai/api/adminAiApi.ts`
   - `frontend/src/domains/admin-ai/pages/{ModelsManagementPage,McpManagementPage,SkillsManagementPage,ToolsManagementPage,AgentsManagementPage,TeamsManagementPage}.tsx`
   - `frontend/src/domains/admin-ai/components/*`
2. **`author-b-cases-fe`** (Owns B2 API matching UI & B3 import/export modal):
   - `frontend/src/domains/api-testing/components/ApiLinkedCasesPanel.tsx`
   - `frontend/src/domains/test-management/components/{TestCaseImportModal,TestCaseImportConfigStep,TestCaseImportPreviewStep,TestCaseExportModal}.tsx`
   - `frontend/src/domains/test-management/api/testManagementApi.ts`
3. **`author-b-ops-fe`** (Owns B4–B7 operational pages & paginated task/conversation lists):
   - `frontend/src/domains/web-testing/pages/WebTestingPage.tsx`
   - `frontend/src/domains/security-testing/pages/SecurityTestingPage.tsx`
   - `frontend/src/domains/data-factory/pages/DataFactoryPage.tsx`
   - `frontend/src/domains/mocking/pages/MockServicePage.tsx`
   - `frontend/src/domains/agent-workbench/pages/MyTasksPage.tsx`
   - `frontend/src/domains/agent-workbench/components/ConversationSidebar.tsx` (coordinate with Track A)

> **Shared Contract Rule**: Any backend schema/endpoint change must be followed by `openapi.json` export and `npm run gen:api` (`schema.d.ts`) before Wave 3 frontend authors consume the new fields.
