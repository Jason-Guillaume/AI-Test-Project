/**
 * 系统管理后台 API：用户管理、组织与成员管理、API 令牌与系统健康检查。
 */
import axios from 'axios';
import { httpClient } from '@/shared/api/httpClient';
import type {
  ApiTokenCreateResponse,
  ApiTokenOut,
  OrgMemberOut,
  OrganizationOut,
  Paginated,
  Schemas,
  UserOut,
} from '@/shared/api/types';

export interface PlatformDashboardDailyPoint {
  date: string;
  pipeline: number;
  agent: number;
  other: number;
}

export interface PlatformModelUsageRow {
  model_kind: string;
  provider: string;
  model_count: number;
  active_count: number;
  total_tokens: number;
  estimated_tokens: number;
}

export interface PlatformHealthItem {
  status: 'ok' | 'unavailable' | 'unknown' | 'error' | string;
  detail?: string;
  count?: number;
  last_heartbeat?: string | null;
  leader_lock_ttl_seconds?: number | null;
}

export interface PlatformDashboardData {
  range: { since: string; until: string; days: number; timezone: string };
  organization_id: number | null;
  kpis: { pipeline_runs: number; agent_jobs: number; agent_tasks: number; other_jobs: number };
  daily: PlatformDashboardDailyPoint[];
  status_distribution: Record<string, Record<string, number>>;
  model_usage: PlatformModelUsageRow[];
  model_usage_scope: string;
  health: {
    database?: PlatformHealthItem;
    redis?: PlatformHealthItem;
    queue_depth?: number | null;
    workers?: PlatformHealthItem;
    scheduler?: PlatformHealthItem;
  };
  refreshed_at: string;
}

export const adminSystemApi = {
  listUsers: (params: { page?: number; page_size?: number; keyword?: string; is_active?: boolean }) =>
    httpClient.get<Paginated<UserOut>>('/users', { params }).then((r) => r.data),
  createUser: (body: Schemas['UserCreateRequest']) =>
    httpClient.post<UserOut>('/users', body).then((r) => r.data),
  updateUser: (userId: number, body: Schemas['UserUpdateRequest']) =>
    httpClient.patch<UserOut>(`/users/${userId}`, body).then((r) => r.data),
  resetPassword: (userId: number, new_password: string) =>
    httpClient.post<void>(`/users/${userId}/reset-password`, { new_password }).then(() => undefined),

  listOrganizations: (params: { page?: number; page_size?: number; keyword?: string }) =>
    httpClient.get<Paginated<OrganizationOut>>('/organizations', { params }).then((r) => r.data),
  createOrganization: (body: Schemas['OrganizationCreateRequest']) =>
    httpClient.post<OrganizationOut>('/organizations', body).then((r) => r.data),
  updateOrganization: (orgId: number, body: Schemas['OrganizationUpdateRequest']) =>
    httpClient.patch<OrganizationOut>(`/organizations/${orgId}`, body).then((r) => r.data),
  deleteOrganization: (orgId: number) =>
    httpClient.delete<void>(`/organizations/${orgId}`).then(() => undefined),
  listOrgMembers: (orgId: number) =>
    httpClient.get<OrgMemberOut[]>(`/organizations/${orgId}/members`).then((r) => r.data),
  addOrgMember: (orgId: number, body: Schemas['OrgMemberAddRequest']) =>
    httpClient.post<OrgMemberOut>(`/organizations/${orgId}/members`, body).then((r) => r.data),
  updateOrgMember: (orgId: number, userId: number, body: Schemas['OrgMemberUpdateRequest']) =>
    httpClient.patch<OrgMemberOut>(`/organizations/${orgId}/members/${userId}`, body).then((r) => r.data),
  removeOrgMember: (orgId: number, userId: number) =>
    httpClient.delete<void>(`/organizations/${orgId}/members/${userId}`).then(() => undefined),

  listApiTokens: () => httpClient.get<ApiTokenOut[]>('/api-tokens').then((r) => r.data),
  createApiToken: (body: Schemas['ApiTokenCreateRequest']) =>
    httpClient.post<ApiTokenCreateResponse>('/api-tokens', body).then((r) => r.data),
  revokeApiToken: (tokenId: number) =>
    httpClient.delete<void>(`/api-tokens/${tokenId}`).then(() => undefined),

  getPlatformDashboard: (params?: { days?: number; organization_id?: number }) =>
    httpClient.get<PlatformDashboardData>('/admin/platform-dashboard', { params }).then((r) => r.data),
  checkReadiness: () => axios.get<{ status: string }>('/readyz').then((r) => r.data),
  checkHealth: () => axios.get<{ status: string }>('/healthz').then((r) => r.data),
};
