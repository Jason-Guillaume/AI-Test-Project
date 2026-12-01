/**
 * 系统管理后台 API：用户管理、组织与成员管理、API 令牌、审计日志与系统健康检查。
 */
import axios from 'axios';
import { httpClient } from '@/shared/api/httpClient';
import type {
  ApiTokenCreateResponse,
  ApiTokenOut,
  AuditLogOut,
  OrgMemberOut,
  OrganizationOut,
  Paginated,
  Schemas,
  UserOut,
} from '@/shared/api/types';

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

  listAuditLogs: (params: { page?: number; page_size?: number; action?: string; keyword?: string }) =>
    httpClient.get<Paginated<AuditLogOut>>('/audit-logs', { params }).then((r) => r.data),

  checkReadiness: () => axios.get<{ status: string }>('/readyz').then((r) => r.data),
  checkHealth: () => axios.get<{ status: string }>('/healthz').then((r) => r.data),
};
