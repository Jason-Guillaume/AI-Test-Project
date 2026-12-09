/**
 * SuperAgent 协作任务、版本化 DAG 计划、Worker 实例、产物审核、人工 Inbox 与 Trace 类型契约。
 */

export type TaskMode = 'auto' | 'direct' | 'execute' | 'plan_first';
export type WorkerControlAction = 'pause' | 'cancel' | 'retry';
export type HumanRequestType = 'plan_confirm' | 'missing_input' | 'risk_approval' | 'artifact_review';
export type HumanDecision = 'approve' | 'approved' | 'reject' | 'rejected' | 'submit' | 'submitted';

export interface PlanNodeSpec {
  node_key: string;
  title: string;
  node_type?: 'worker' | 'review';
  role_template: string;
  depends_on?: string[];
  inputs?: Record<string, unknown>;
  output_schema?: string;
  tool_scope?: string[];
  skill_slugs?: string[];
  mcp_ids?: number[];
  token_budget?: number;
  timeout_seconds?: number;
  max_retries?: number;
  is_idempotent?: boolean;
  requires_confirmation?: boolean;
  produces_artifact_type?: string | null;
}

export interface PlanEdgeSpec { source: string; target: string }
export interface SuperAgentTask {
  id: number;
  organization_id: number;
  project_id: number;
  session_id: number;
  parent_job_id?: number | null;
  team_id?: number | null;
  created_by: number;
  title: string;
  goal: string;
  mode: string;
  status: string;
  phase: string;
  status_reason: string;
  current_plan_version: number;
  max_concurrency: number;
  token_budget: number;
  cost_budget_usd: number;
  timeout_seconds: number;
  max_rework_rounds: number;
  rework_count: number;
  page_context_json: Record<string, unknown>;
  context_refs_json: unknown[];
  effective_team_snapshot_json: Record<string, unknown>;
  usage_json: Record<string, unknown>;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface PlanRevision {
  id: number;
  task_id: number;
  project_id: number;
  version_no: number;
  goal: string;
  status: string;
  nodes_json: PlanNodeSpec[];
  edges_json: PlanEdgeSpec[];
  validation_errors_json: string[];
  created_by_role: string;
  confirmed_by: number | null;
  confirmed_at: string | null;
  created_at: string;
}

export interface WorkerRun {
  id: number;
  task_id: number;
  project_id: number;
  plan_version: number;
  node_key: string;
  role_template: string;
  title: string;
  job_id: number | null;
  status: string;
  phase: string;
  status_reason: string;
  depends_on_keys: string[];
  input_json: Record<string, unknown>;
  output_json: Record<string, unknown> | null;
  model_config_id: number | null;
  actual_model_name: string;
  actual_provider: string;
  attempt_no: number;
  max_retries: number;
  usage_json: Record<string, unknown>;
  tool_calls_count: number;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
}

export interface HumanRequest {
  id: number;
  project_id: number;
  task_id: number;
  worker_run_id: number | null;
  approval_id: number | null;
  artifact_id: number | null;
  request_type: string;
  title: string;
  prompt: string;
  schema_json?: Record<string, unknown>;
  payload_json: Record<string, unknown>;
  bound_revision: number;
  impact_summary: string;
  risk_level: string;
  status: string;
  response_json: Record<string, unknown> | null;
  requested_by_worker: string;
  decided_by: number | null;
  decided_at: string | null;
  created_at: string;
}

/** 服务端分页的人工介入事项；pending_total 为不受当前筛选影响的项目待处理总数。 */
export interface HumanRequestPage {
  items: HumanRequest[];
  total: number;
  page: number;
  page_size: number;
  pending_total: number;
}
export interface CommittedRecordRef {
  item_id?: string;
  idempotent_reused?: boolean;
  resource_type?: string;
  id?: number;
  artifact_id?: number;
  defect_key?: string;
  code?: string;
  rel_path?: string;
  title?: string;
  action?: string;
  version?: number;
  local_project_id?: number;
  run_id?: number;
}

export interface SuperAgentArtifact {
  id: number;
  project_id: number;
  task_id: number;
  worker_run_id: number | null;
  artifact_type: string;
  title: string;
  status: string;
  current_revision: number;
  review_status: string;
  review_report_json: Record<string, unknown>;
  source_refs_json: Array<Record<string, unknown>>;
  committed_refs_json: Record<string, CommittedRecordRef>;
  version: number;
  created_by_worker: string;
  created_at: string;
  updated_at: string;
}

export interface ArtifactRevision {
  id: number;
  artifact_id: number;
  project_id: number;
  revision_no: number;
  author_type: string;
  author_label: string;
  author_user_id: number | null;
  base_revision: number;
  content_json: Record<string, unknown>;
  diff_summary_json: Record<string, unknown>;
  is_suggestion: boolean;
  created_at: string;
}

export interface ArtifactDetailResponse {
  artifact: SuperAgentArtifact; current_content: Record<string, unknown>;
  revisions: ArtifactRevision[]; suggestions: ArtifactRevision[];
}
export interface ArtifactItemDiff {
  item_id: string; action: 'added' | 'removed' | 'modified';
  changed_fields?: string[]; old?: Record<string, unknown>; new?: Record<string, unknown>;
}
export interface ArtifactDiffResponse {
  artifact_id: number; from_rev: number; to_rev: number; changed_field_count: number;
  field_diffs: Array<{ field: string; old: unknown; new: unknown }>;
  item_diffs: ArtifactItemDiff[]; unified_diffs: Record<string, string>;
}
export interface ArtifactCommitResponse {
  artifact_id: number; approved_revision: number; status: string;
  committed: CommittedRecordRef[]; skipped_unselected: number;
}

export interface SuperAgentEventEnvelope {
  schema_version?: string;
  event_id: number | string;
  id: number;
  sequence?: number;
  cursor?: number | null;
  persisted?: boolean;
  event_type: string;
  event_family: string;
  project_id: number;
  task_id: number | null;
  session_id: number | null;
  turn_id?: number | null;
  worker_id?: number | null;
  worker_run_id: number | null;
  attempt_id?: string | null;
  attempt_no?: number | null;
  plan_version?: number | null;
  job_id: number | null;
  job_event_id?: number | null;
  correlation_id?: string;
  trace_id: string;
  timestamp: string | null;
  payload: Record<string, unknown>;
}

export interface TaskDetailResponse {
  task: SuperAgentTask;
  plans: PlanRevision[];
  workers: WorkerRun[];
  human_requests: HumanRequest[];
  artifacts: SuperAgentArtifact[];
}

export type TaskModelRole = 'supervisor' | 'planner' | 'worker' | 'reviewer';

export interface TaskCreateRequest {
  title?: string;
  goal: string;
  mode?: TaskMode;
  team_id?: number | null;
  role_model_ids?: Partial<Record<TaskModelRole, number>>;
  session_id?: number | null;
  page_context?: Record<string, unknown> | null;
  nodes?: PlanNodeSpec[];
  edges?: PlanEdgeSpec[];
  max_concurrency?: number;
  token_budget?: number;
  cost_budget_usd?: number;
  timeout_seconds?: number;
}
export interface SupervisorDirectReply { message_id: number; reply: string; citations?: Array<Record<string, unknown>> }
export interface TaskCreateResponse { task: SuperAgentTask; plan: PlanRevision | null; supervisor_reply?: SupervisorDirectReply; human_request_id?: number }
export interface TaskChatResponse {
  task_id: number;
  session_id: number;
  message_id: number;
  reply: string;
  task_phase: string;
  proposal?: {
    kind?: 'plan_change';
    action?: 'pause' | 'resume' | 'cancel' | 'retry';
    change_kind?: string;
    summary?: string;
    worker_id: number | null;
    plan_version: number;
    preview?: { summary?: string; risk?: string; target_node_key?: string };
  } | null;
}
export interface PlanReviseResponse {
  task: SuperAgentTask;
  plan: PlanRevision;
  revision_impact: { valid: boolean; errors: string[]; preserved_nodes: string[]; added_nodes: string[]; removed_unstarted_nodes: string[]; affected_downstream_nodes: string[] };
}
export interface RecoverTaskResponse {
  project_id: number;
  recovered_worker_ids: number[];
  manual_retry_required: Array<{ task_id: number; worker_run_id: number; node_key: string; reason: string; manual_retry_path: string }>;
  tasks_to_schedule: number[];
}
export interface AiTracesResponse {
  project_id: number;
  workers: Array<{ worker_run_id: number; task_id: number; node_key: string; role_template: string; phase: string; attempt_no: number; actual_model_name: string; actual_provider: string; usage: Record<string, unknown>; tool_calls_count: number; started_at: string | null; finished_at: string | null }>;
  events: Array<{ id: number; task_id: number | null; worker_run_id: number | null; event_family: string; trace_id: string; payload: Record<string, unknown>; created_at: string }>;
  tool_logs: Array<{ id: number; tool_name: string; tool_source: string; status: string; duration_ms: number; trace_id: string; created_at: string }>;
}
export interface AgentTeamSummary {
  id: number; project_id: number; name: string; slug: string; description: string;
  max_concurrency: number; token_budget: number; cost_budget_usd: number; timeout_seconds: number;
  max_nodes: number; max_rework_rounds: number; version: number; enabled: boolean; is_default: boolean;
}
