/**
 * 自动化测试中心（流水线 MCP 接入）前端接口契约。
 *
 * 与后端 backend/app/features/automation_center/schemas.py 保持一致；
 * 凭据字段（mcp_secret）只在创建/更新请求中出现，响应仅返回 secret_configured 布尔标识。
 */

export type AutomationProviderType = 'MCP';
export type AutomationProviderHistoryType = 'MCP' | 'YUNXIAO' | 'DAGU' | 'LEGACY';
export type McpAuthType = 'none' | 'bearer' | 'basic';
export type McpServerProfile = 'jenkins' | 'custom';
export type ProjectBindingStatus = 'BOUND' | 'REBIND_REQUIRED';
export type AutomationExecutionStatus =
  | 'PENDING'
  | 'RUNNING'
  | 'SUCCESS'
  | 'FAILED'
  | 'CANCELLED'
  | 'TIMEOUT'
  | 'UNVERIFIED';

export interface McpToolSummary {
  name: string;
  description?: string;
}

export interface McpCapabilities {
  resolved_tools?: Record<string, string>;
  missing_required_tools?: string[];
  optional_capabilities?: {
    console_log?: boolean;
    stop_build?: boolean;
  };
  discovered_tool_count?: number;
  server_name?: string;
  server_version?: string;
  protocol_version?: string;
}

export interface AutomationIntegration {
  id: number;
  project_id: number;
  name: string;
  provider_type: AutomationProviderHistoryType;
  enabled: boolean;
  mcp_endpoint: string | null;
  mcp_auth_type: McpAuthType;
  mcp_username: string | null;
  secret_configured: boolean;
  mcp_server_profile: McpServerProfile;
  mcp_tool_mapping: Record<string, unknown>;
  connection_status: 'unknown' | 'connected' | 'error' | 'archived' | string;
  executable_ready: boolean;
  discovered_tools: McpToolSummary[];
  capabilities: McpCapabilities;
  last_checked_at: string | null;
  last_error: string | null;
  default_timeout_seconds: number;
  created_at: string;
  updated_at?: string | null;
}

export interface ConnectionTestResult {
  ok: boolean;
  executable_ready: boolean;
  message: string;
  service_version?: string | null;
  server_name?: string | null;
  discovered_tools: McpToolSummary[];
  capabilities: McpCapabilities;
  missing_required_tools: string[];
}

export interface RemoteJob {
  full_name: string;
  name: string;
  url: string;
  description: string;
  buildable: boolean;
}

export interface AutomationProject {
  id: number;
  project_id: number;
  integration_config_id: number;
  integration_config_name: string;
  provider_type: AutomationProviderHistoryType;
  binding_status: ProjectBindingStatus;
  legacy_provider_type: string | null;
  name: string;
  description: string;
  repository_url: string;
  repository_id: string;
  pipeline_id: string;
  pipeline_name: string;
  default_branch: string;
  default_environment: string;
  pytest_args: string;
  test_tags: string;
  test_scope: string;
  pipeline_params: Record<string, string>;
  timeout_seconds: number;
  notification_channel_id: number | null;
  notify_condition: 'ALWAYS' | 'ONLY_FAILED' | 'NEVER';
  enabled: boolean;
  last_status: string | null;
  last_execution_at: string | null;
  created_at: string;
}

export interface AutomationExecution {
  id: number;
  project_id: number;
  automation_project_id: number;
  automation_project_name: string;
  integration_config_id: number | null;
  integration_config_name: string;
  pipeline_id: string;
  pipeline_run_id: string | null;
  external_queue_id: string | null;
  external_build_number: string | null;
  provider_type: AutomationProviderHistoryType;
  legacy_provider_type: string | null;
  external_run_url: string;
  trigger_source: string;
  status: AutomationExecutionStatus;
  dispatch_state: string;
  sync_stopped: boolean;
  stop_requested: boolean;
  stop_reason: 'CANCELLED' | 'TIMEOUT' | null;
  branch: string;
  environment_name: string;
  pytest_args: string;
  test_tags: string;
  test_scope: string;
  git_commit: string;
  external_status: string;
  log_excerpt: string;
  error_message: string;
  started_at: string | null;
  finished_at: string | null;
  duration_ms: number | null;
  notify_status: string;
  report_id: number | null;
  created_at: string;
}

export interface AutomationReport {
  id: number;
  execution_id: number;
  project_id: number;
  automation_project_id: number;
  automation_project_name: string;
  status: string;
  total_cases: number;
  passed_cases: number;
  failed_cases: number;
  broken_cases: number;
  skipped_cases: number;
  unknown_cases: number;
  pass_rate: number;
  duration_ms: number | null;
  suite_summary: Array<{
    name: string;
    total: number;
    passed: number;
    failed: number;
    broken: number;
    skipped: number;
  }>;
  history_included: boolean;
  branch: string;
  environment_name: string;
  git_commit: string;
  provider_type: AutomationProviderHistoryType;
  external_run_url: string;
  generated_at: string | null;
  created_at: string;
}

export interface ReportGrant {
  token: string;
  expires_at: string;
  index_url: string;
}

export interface Paginated<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

export interface ConsoleLog {
  execution_id: number;
  content: string;
  truncated: boolean;
}
