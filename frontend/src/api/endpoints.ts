/**
 * 平台 V2 强类型业务 API 封装（所有实体类型直接来源于 OpenAPI 自动生成的 schema.d.ts）。
 */
import { httpClient } from '@/api/client';
import type { components } from '@/api/schema';

export type UserOut = components['schemas']['UserOut'];
export type TokenResponse = components['schemas']['TokenResponse'];
export type OrganizationOut = components['schemas']['OrganizationOut'];
export type OrgMemberOut = components['schemas']['OrgMemberOut'];
export type ProjectOut = components['schemas']['ProjectOut'];
export type ProjectMemberOut = components['schemas']['ProjectMemberOut'];
export type EnvironmentOut = components['schemas']['EnvironmentOut'];
export type CredentialOut = components['schemas']['CredentialOut'];
export type AuthorizedTargetOut = components['schemas']['AuthorizedTargetOut'];
export type AuditLogOut = components['schemas']['AuditLogOut'];
export type DashboardOverviewOut = components['schemas']['DashboardOverviewOut'];

export interface Paginated<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

export const authApi = {
  login: (body: components['schemas']['LoginRequest']) =>
    httpClient.post<TokenResponse>('/auth/login', body).then((r) => r.data),
  register: (body: components['schemas']['RegisterRequest']) =>
    httpClient.post<UserOut>('/auth/register', body).then((r) => r.data),
  logout: () => httpClient.post<void>('/auth/logout').then(() => undefined),
  me: () => httpClient.get<UserOut>('/auth/me').then((r) => r.data),
  changePassword: (body: components['schemas']['ChangePasswordRequest']) =>
    httpClient.post<void>('/auth/change-password', body).then(() => undefined),
};

export const dashboardApi = {
  overview: () => httpClient.get<DashboardOverviewOut>('/dashboard/overview').then((r) => r.data),
};

export const usersApi = {
  list: (params: { page?: number; page_size?: number; keyword?: string; is_active?: boolean }) =>
    httpClient.get<Paginated<UserOut>>('/users', { params }).then((r) => r.data),
  create: (body: components['schemas']['UserCreateRequest']) =>
    httpClient.post<UserOut>('/users', body).then((r) => r.data),
  update: (userId: number, body: components['schemas']['UserUpdateRequest']) =>
    httpClient.patch<UserOut>(`/users/${userId}`, body).then((r) => r.data),
  resetPassword: (userId: number, new_password: string) =>
    httpClient.post<void>(`/users/${userId}/reset-password`, { new_password }).then(() => undefined),
};

export const organizationsApi = {
  list: (params: { page?: number; page_size?: number; keyword?: string }) =>
    httpClient.get<Paginated<OrganizationOut>>('/organizations', { params }).then((r) => r.data),
  create: (body: components['schemas']['OrganizationCreateRequest']) =>
    httpClient.post<OrganizationOut>('/organizations', body).then((r) => r.data),
  update: (orgId: number, body: components['schemas']['OrganizationUpdateRequest']) =>
    httpClient.patch<OrganizationOut>(`/organizations/${orgId}`, body).then((r) => r.data),
  remove: (orgId: number) => httpClient.delete<void>(`/organizations/${orgId}`).then(() => undefined),
  listMembers: (orgId: number) =>
    httpClient.get<OrgMemberOut[]>(`/organizations/${orgId}/members`).then((r) => r.data),
  addMember: (orgId: number, body: components['schemas']['OrgMemberAddRequest']) =>
    httpClient.post<OrgMemberOut>(`/organizations/${orgId}/members`, body).then((r) => r.data),
  updateMember: (orgId: number, userId: number, role: 'owner' | 'admin' | 'member') =>
    httpClient.patch<OrgMemberOut>(`/organizations/${orgId}/members/${userId}`, { role }).then((r) => r.data),
  removeMember: (orgId: number, userId: number) =>
    httpClient.delete<void>(`/organizations/${orgId}/members/${userId}`).then(() => undefined),
};

export const projectsApi = {
  list: (params: {
    page?: number;
    page_size?: number;
    organization_id?: number;
    keyword?: string;
    include_archived?: boolean;
  }) => httpClient.get<Paginated<ProjectOut>>('/projects', { params }).then((r) => r.data),
  get: (projectId: number) => httpClient.get<ProjectOut>(`/projects/${projectId}`).then((r) => r.data),
  create: (body: components['schemas']['ProjectCreateRequest']) =>
    httpClient.post<ProjectOut>('/projects', body).then((r) => r.data),
  update: (projectId: number, body: components['schemas']['ProjectUpdateRequest']) =>
    httpClient.patch<ProjectOut>(`/projects/${projectId}`, body).then((r) => r.data),
  archive: (projectId: number) =>
    httpClient.post<ProjectOut>(`/projects/${projectId}/archive`).then((r) => r.data),
  restore: (projectId: number) =>
    httpClient.post<ProjectOut>(`/projects/${projectId}/restore`).then((r) => r.data),
  remove: (projectId: number) => httpClient.delete<void>(`/projects/${projectId}`).then(() => undefined),
  listMembers: (projectId: number) =>
    httpClient.get<ProjectMemberOut[]>(`/projects/${projectId}/members`).then((r) => r.data),
  addMember: (projectId: number, body: components['schemas']['ProjectMemberAddRequest']) =>
    httpClient.post<ProjectMemberOut>(`/projects/${projectId}/members`, body).then((r) => r.data),
  removeMember: (projectId: number, userId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/members/${userId}`).then(() => undefined),
  listEnvironments: (projectId: number) =>
    httpClient.get<EnvironmentOut[]>(`/projects/${projectId}/environments`).then((r) => r.data),
  createEnvironment: (projectId: number, body: components['schemas']['EnvironmentCreateRequest']) =>
    httpClient.post<EnvironmentOut>(`/projects/${projectId}/environments`, body).then((r) => r.data),
  deleteEnvironment: (projectId: number, envId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/environments/${envId}`).then(() => undefined),
  listCredentials: (projectId: number) =>
    httpClient.get<CredentialOut[]>(`/projects/${projectId}/credentials`).then((r) => r.data),
  createCredential: (projectId: number, body: components['schemas']['CredentialCreateRequest']) =>
    httpClient.post<CredentialOut>(`/projects/${projectId}/credentials`, body).then((r) => r.data),
  deleteCredential: (projectId: number, credentialId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/credentials/${credentialId}`).then(() => undefined),
  listTargets: (projectId: number) =>
    httpClient.get<AuthorizedTargetOut[]>(`/projects/${projectId}/targets`).then((r) => r.data),
  createTarget: (projectId: number, body: components['schemas']['AuthorizedTargetCreateRequest']) =>
    httpClient.post<AuthorizedTargetOut>(`/projects/${projectId}/targets`, body).then((r) => r.data),
  deleteTarget: (projectId: number, targetId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/targets/${targetId}`).then(() => undefined),
};

export const auditsApi = {
  list: (params: {
    page?: number;
    page_size?: number;
    organization_id?: number;
    action?: string;
    keyword?: string;
  }) => httpClient.get<Paginated<AuditLogOut>>('/audit-logs', { params }).then((r) => r.data),
};
