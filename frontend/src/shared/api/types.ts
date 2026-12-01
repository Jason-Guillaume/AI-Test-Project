/**
 * 基于 OpenAPI 自动生成类型（@/api/schema）导出的共享强类型契约别名。
 * 严禁手工修改 src/api/schema.d.ts，本文件仅做只读语义别名导出。
 */
import type { components } from '@/api/schema';

export type Schemas = components['schemas'];

export interface Paginated<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

export type UserOut = Schemas['UserOut'];
export type TokenResponse = Schemas['TokenResponse'];
export type OrganizationOut = Schemas['OrganizationOut'];
export type OrgMemberOut = Schemas['OrgMemberOut'];
export type ProjectOut = Schemas['ProjectOut'];
export type ProjectMemberOut = Schemas['ProjectMemberOut'];
export type EnvironmentOut = Schemas['EnvironmentOut'];
export type CredentialOut = Schemas['CredentialOut'];
export type AuthorizedTargetOut = Schemas['AuthorizedTargetOut'];
export type AuditLogOut = Schemas['AuditLogOut'];
export type DashboardOverviewOut = Schemas['DashboardOverviewOut'];
export type ApiTokenOut = Schemas['ApiTokenOut'];
export type ApiTokenCreateResponse = Schemas['ApiTokenCreateResponse'];
export type ApiCollectionOut = Schemas['ApiCollectionOut'];
export type ApiDefinitionOut = Schemas['ApiDefinitionOut'];
export type ApiDebugHistoryOut = Schemas['ApiDebugHistoryOut'];
export type ApiDebugResponse = Schemas['ApiDebugResponse'];
export type TestCaseOut = Schemas['TestCaseOut'];
export type TestSuiteOut = Schemas['TestSuiteOut'];
export type TestPlanOut = Schemas['TestPlanOut'];
export type TestRunOut = Schemas['TestRunOut'];
export type TestResultOut = Schemas['TestResultOut'];
export type BusinessScenarioOut = Schemas['BusinessScenarioOut'];
export type DefectOut = Schemas['DefectOut'];
export type DefectCommentOut = Schemas['DefectCommentOut'];
export type DefectShareBatchOut = Schemas['DefectShareBatchOut'];
export type PublicShareBatchView = Schemas['PublicShareBatchView'];
export type ReportOut = Schemas['ReportOut'];
export type ReportTrendPoint = Schemas['ReportTrendPoint'];
export type PipelineOut = Schemas['PipelineOut'];
export type GitRepoOut = Schemas['GitRepoOut'];
export type ExecutionJobOut = Schemas['JobOut'];
export type ArtifactOut = Schemas['ArtifactOut'];
export type DataPoolOut = Schemas['DataPoolOut'];
export type DataTemplateOut = Schemas['DataTemplateOut'];
export type MockRuleOut = Schemas['MockRuleOut'];
export type MockCallLogOut = Schemas['MockLogOut'];
export type WebPageObjectOut = Schemas['WebPageObjectOut'];
export type WebAuthProfileOut = Schemas['WebAuthProfileOut'];
export type SecurityScanConfigOut = Schemas['SecurityScanConfigOut'];
export type SecurityFindingOut = Schemas['SecurityFindingOut'];
export type KnowledgeDocumentOut = Schemas['KnowledgeDocOut'];
export type ModelConfigOut = Schemas['ModelConfigOut'];
export type AgentConfigOut = Schemas['AgentConfigOut'];
export type AgentSkillOut = Schemas['AgentSkillOut'];
export type McpServerOut = Schemas['McpServerOut'];
export type SessionOut = Schemas['SessionOut'];
export type MessageOut = Schemas['MessageOut'];
export type ApprovalOut = Schemas['ApprovalOut'];
