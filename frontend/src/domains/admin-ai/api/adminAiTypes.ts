/**
 * 系统管理后台 - AI 治理响应与载荷强类型定义（基于 OpenAPI Schema 衍生，禁止交叉类型补丁）。
 */
import type { Schemas } from '@/shared/api/types';

export type ModelConfigCreatePayload = Omit<
  Schemas['ModelConfigCreate'],
  'input_price_per_1k' | 'output_price_per_1k'
>;

export type ModelConfigUpdatePayload = Omit<
  Schemas['ModelConfigUpdate'],
  'input_price_per_1k' | 'output_price_per_1k'
>;

export type ModelProbeMode = Schemas['ModelProbeRequest']['probe_mode'];

export interface ModelProbeItemResult {
  ok?: boolean;
  supported?: boolean;
  verified?: boolean;
  skipped?: boolean;
  is_test_double?: boolean;
  status_code?: number;
  stream_protocol?: string;
  error_category?: string;
  detail?: string;
}

export interface ModelProbeResponse {
  ok: boolean;
  probe_mode: string;
  provider: string;
  model_kind: string;
  model_id: string;
  detail?: string;
  error_category?: string;
  latency_ms?: number;
  protocol?: string;
  request_id?: string;
  is_test_double?: boolean;
  dimension?: number;
  fingerprint?: string;
  connectivity?: ModelProbeItemResult;
  streaming?: ModelProbeItemResult;
  tool_calling?: ModelProbeItemResult;
  structured_output?: ModelProbeItemResult;
  capability_probe?: Record<string, unknown>;
}

export interface ModelReferencesResponse {
  model_id: number;
  model_name: string;
  is_active: boolean;
  total_references: number;
  active_references_count: number;
  has_active_references: boolean;
  agents: {
    count: number;
    items: Array<{ id: number; project_id: number; name: string; enabled: boolean; fields: string[] }>;
  };
  teams: {
    count: number;
    items: Array<{ id: number; project_id: number; name: string; enabled: boolean; roles: string[] }>;
  };
  knowledge_bases: {
    count: number;
    items: Array<{ id: number; project_id: number; name: string; fields: string[] }>;
  };
  fallback_models: {
    count: number;
    items: Array<{ id: number; name: string; is_active: boolean }>;
  };
}

export interface ModelDeleteResponse {
  deleted: boolean;
  archived: boolean;
  model_id: number;
  replaced_by?: number | null;
  references: ModelReferencesResponse;
}

export interface McpDiscoveryDiff {
  added_tools: string[];
  removed_tools: string[];
  unchanged_tools: string[];
}

export interface McpDiscoverResponse {
  ok: boolean;
  transport: string;
  detail?: string;
  tools: unknown[];
  diff?: McpDiscoveryDiff;
  added_tools?: string[];
  removed_tools?: string[];
  unchanged_tools?: string[];
}

export interface McpServerReferencesResponse {
  server_id: number;
  name: string;
  agents: {
    count: number;
    items: Array<{ id: number; name: string; slug: string; enabled: boolean }>;
  };
  can_delete: boolean;
}

export interface McpToolPolicy {
  enabled?: boolean;
  risk_level?: string;
  requires_approval?: boolean;
  timeout_seconds?: number;
}

export interface McpToolDebugResponse {
  ok: boolean;
  validated?: boolean;
  server_id: number;
  tool_name: string;
  read_only: boolean;
  requires_approval: boolean;
  risk_level: string;
  input_schema?: Record<string, unknown>;
  trust_level?: string;
  result?: unknown;
}

export interface SkillImportPreviewItem {
  slug: string;
  name: string;
  version: string;
  conflict: boolean;
  existing_version?: string | null;
  action: 'create' | 'overwrite' | 'skip';
}

export interface SkillImportPreviewResponse {
  valid: boolean;
  conflict_strategy: string;
  errors: string[];
  warnings: string[];
  unauthorized_scripts: string[];
  detected_scripts: string[];
  summary: {
    total: number;
    create_count: number;
    overwrite_count: number;
    skip_count: number;
    conflict_count: number;
  };
  items: SkillImportPreviewItem[];
}

export interface SkillReferencesResponse {
  skill_id: number;
  slug: string;
  name: string;
  version: string;
  agents: {
    count: number;
    items: Array<{ id: number; name: string; slug: string; enabled: boolean }>;
  };
  can_delete: boolean;
  usage_summary: {
    sessions_loaded_count: number;
    tool_invocation_count: number;
    revision_count: number;
    last_used_at: string | null;
    recent_sessions: Array<{ id: number; title: string; status: string; updated_at: string }>;
  };
}

export interface AgentReferencesResponse {
  agent_id: number;
  name: string;
  slug: string;
  enabled: boolean;
  teams: {
    count: number;
    items: Array<{ id: number; name: string; enabled: boolean; is_default: boolean; roles: string[] }>;
  };
  active_sessions_count: number;
  total_sessions_count: number;
  active_worker_runs_count: number;
  can_delete: boolean;
  can_disable: boolean;
  blocking_reasons: string[];
  diagnostics: {
    healthy: boolean;
    errors: string[];
    warnings: string[];
    models: {
      default_model?: { id: number; name?: string; healthy?: boolean; is_active: boolean; last_health_status?: string; supports_tool_calling?: boolean } | null;
      fallback_model?: { id: number; name?: string; healthy?: boolean; is_active: boolean; last_health_status?: string; supports_tool_calling?: boolean } | null;
    };
    skills: { bound: string[]; missing: string[]; disabled: string[] };
    tools: { bound: string[]; unknown: string[] };
    mcp_servers: { bound: number[]; missing: number[]; disabled: string[] };
  };
}

export interface ToolLogsPagedParams {
  page?: number;
  page_size?: number;
  tool_name?: string;
  status?: string;
  tool_source?: string;
  task_id?: number;
  trace_id?: string;
  start_at?: string;
  end_at?: string;
}
