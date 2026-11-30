/**
 * 自动化测试中心与项目集成 API 客户端。
 *
 * 复用统一 Axios 客户端（baseURL 已包含 /api/v1），涵盖：
 * - 项目代码仓库（云效 Codeup 只读接入与分支查询）
 * - 项目流水线平台连接（Jenkins MCP 及兼容扩展）
 * - 自动化项目、执行触发与状态同步、历史 Allure 报告
 */
import { api } from '@/shared/api/client';
import type {
  AutomationExecution,
  AutomationIntegration,
  AutomationProject,
  AutomationReport,
  CodeBranchList,
  CodeRepository,
  CodeRepositoryTestResult,
  ConnectionTestResult,
  ConsoleLog,
  LocalExecutionTrigger,
  LocalProfileOption,
  LocalVersion,
  Paginated,
  RemoteJob,
  ReportGrant,
} from '@/features/automation/contracts';

export const automationApi = {
  /** 列出当前项目绑定的代码仓库（云效 Codeup）。 */
  listRepositories: (projectId: number) =>
    api.get<Paginated<CodeRepository>>(`/projects/${projectId}/code-repositories`, {
      params: { page: 1, page_size: 100 },
    }),
  /** 绑定代码仓库。访问令牌只在这次请求中上传。 */
  createRepository: (projectId: number, body: object) =>
    api.post<CodeRepository>(`/projects/${projectId}/code-repositories`, body),
  /** 更新代码仓库配置。访问令牌留空表示沿用原值。 */
  updateRepository: (id: number, body: object) =>
    api.patch<CodeRepository>(`/code-repositories/${id}`, body),
  /** 删除代码仓库（移入回收站）。 */
  deleteRepository: (id: number) => api.delete<void>(`/code-repositories/${id}`),
  /** 测试代码仓库只读访问并识别远端默认分支。 */
  testRepository: (id: number) =>
    api.post<CodeRepositoryTestResult>(`/code-repositories/${id}/test-connection`),
  /** 实时查询远端代码库真实分支列表（支持搜索与分页）。 */
  listBranches: (
    repoId: number,
    params?: { page?: number; per_page?: number; search?: string; fetch_all?: boolean },
  ) =>
    api.get<CodeBranchList>(`/code-repositories/${repoId}/branches`, {
      params,
    }),

  /** 列出项目级流水线平台连接（含只读的历史归档配置）。 */
  listIntegrations: (projectId: number) =>
    api.get<Paginated<AutomationIntegration>>(`/projects/${projectId}/automation-integrations`, {
      params: { page: 1, page_size: 100 },
    }),
  /** 添加流水线平台连接。凭据只在这次请求中上传。 */
  createIntegration: (projectId: number, body: object) =>
    api.post<AutomationIntegration>(`/projects/${projectId}/automation-integrations`, body),
  /** 更新流水线平台连接。凭据留空表示沿用原值。 */
  updateIntegration: (id: number, body: object) =>
    api.patch<AutomationIntegration>(`/automation-integrations/${id}`, body),
  /** 删除流水线平台连接。 */
  deleteIntegration: (id: number) => api.delete<void>(`/automation-integrations/${id}`),
  /** 执行握手与能力发现（绝不触发构建）。 */
  testConnection: (id: number, pipelineId?: string) =>
    api.post<ConnectionTestResult>(
      `/automation-integrations/${id}/test-connection`,
      undefined,
      pipelineId ? { params: { pipeline_id: pipelineId } } : undefined,
    ),
  /** 列出指定连接下可绑定的远端任务（如 Jenkins Job）。 */
  listJobs: (id: number, parentFullName?: string) =>
    api.get<{ items: RemoteJob[] }>(
      `/automation-integrations/${id}/jobs`,
      parentFullName ? { params: { parent_full_name: parentFullName } } : undefined,
    ),

  /** 列出自动化项目。 */
  listProjects: (projectId: number) =>
    api.get<Paginated<AutomationProject>>(`/projects/${projectId}/automation-projects`, {
      params: { page: 1, page_size: 100 },
    }),
  /** 创建自动化项目并绑定代码仓库、流水线连接与远端任务。 */
  createProject: (projectId: number, body: object) =>
    api.post<AutomationProject>(`/projects/${projectId}/automation-projects`, body),
  /** 更新或重新绑定自动化项目。 */
  updateProject: (id: number, body: object) =>
    api.patch<AutomationProject>(`/automation-projects/${id}`, body),
  /** 删除自动化项目。 */
  deleteProject: (id: number) => api.delete<void>(`/automation-projects/${id}`),
  /** 只读验证项目绑定的流水线连接与远端任务。 */
  verifyProject: (id: number) =>
    api.post<ConnectionTestResult>(`/automation-projects/${id}/verify`),

  /** 手动触发参数化构建。 */
  trigger: (id: number, body: object) =>
    api.post<AutomationExecution>(`/automation-projects/${id}/executions`, body),
  /** 读取本机开发后端向当前账号提供的已配置脚本。 */
  listLocalProfiles: (projectId: number) =>
    api.get<LocalProfileOption[]>(`/projects/${projectId}/automation-local-profiles`),
  /** 查询本机工作区的当前 Git 版本。 */
  getLocalVersion: (projectId: number, profile: string) =>
    api.get<LocalVersion>(`/projects/${projectId}/automation-local-version`, { params: { profile } }),
  /** 同步返回真实退出结果，给 Git 检查和最长 300 秒的脚本预留时间。 */
  triggerLocal: (id: number, body: LocalExecutionTrigger) =>
    api.post<AutomationExecution>(`/automation-projects/${id}/local-executions`, body, { timeout: 330_000 }),
  /** 执行历史列表（含历史归档记录）。 */
  listExecutions: (projectId: number, params: Record<string, unknown>) =>
    api.get<Paginated<AutomationExecution>>(`/projects/${projectId}/automation-executions`, {
      params,
    }),
  /** 执行详情。 */
  getExecution: (id: number) => api.get<AutomationExecution>(`/automation-executions/${id}`),
  /** 取消构建（按实例暴露的取消工具开放）。 */
  cancel: (id: number) => api.post<AutomationExecution>(`/automation-executions/${id}/cancel`),
  /** 立即同步本次构建状态与实际检出版本。 */
  sync: (id: number) => api.post<AutomationExecution>(`/automation-executions/${id}/sync`),
  /** 读取平台保存或远端提供的构建控制台日志。 */
  consoleLog: (id: number) => api.get<ConsoleLog>(`/automation-executions/${id}/console-log`),

  /** 历史 Allure 报告列表。 */
  listReports: (projectId: number, params: Record<string, unknown> = {}) =>
    api.get<Paginated<AutomationReport>>(`/projects/${projectId}/automation-reports`, {
      params: { page: 1, page_size: 100, ...params },
    }),
  /** 报告趋势。 */
  trend: (projectId: number, automationProjectId?: number) =>
    api.get<AutomationReport[]>(`/projects/${projectId}/automation-report-trend`, {
      params: { automation_project_id: automationProjectId },
    }),
  /** 报告详情。 */
  getReport: (id: number) => api.get<AutomationReport>(`/automation-reports/${id}`),
  /** 对比两次报告。 */
  compare: (leftId: number, rightId: number) =>
    api.get<{ left: AutomationReport; right: AutomationReport; delta: Record<string, number> }>(
      '/automation-reports/compare',
      { params: { left_id: leftId, right_id: rightId } },
    ),
  /** 签发 Allure 页面访问地址。 */
  grant: (id: number) => api.post<ReportGrant>(`/automation-reports/${id}/view-grant`),
};
