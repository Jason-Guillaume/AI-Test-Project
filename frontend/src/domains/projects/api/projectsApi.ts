/**
 * 项目管理与项目级配置 API：项目 CRUD、归档恢复、环境、凭据、授权目标与成员管理。
 */
import { httpClient } from '@/shared/api/httpClient';
import type {
  AuthorizedTargetOut,
  CredentialOut,
  EnvironmentOut,
  Paginated,
  ProjectMemberOut,
  ProjectOut,
  Schemas,
} from '@/shared/api/types';

export const projectsApi = {
  list: (params: {
    page?: number;
    page_size?: number;
    organization_id?: number;
    keyword?: string;
    include_archived?: boolean;
  }) => httpClient.get<Paginated<ProjectOut>>('/projects', { params }).then((r) => r.data),
  create: (body: Schemas['ProjectCreateRequest']) =>
    httpClient.post<ProjectOut>('/projects', body).then((r) => r.data),
  update: (projectId: number, body: Schemas['ProjectUpdateRequest']) =>
    httpClient.patch<ProjectOut>(`/projects/${projectId}`, body).then((r) => r.data),
  archive: (projectId: number) =>
    httpClient.post<ProjectOut>(`/projects/${projectId}/archive`).then((r) => r.data),
  restore: (projectId: number) =>
    httpClient.post<ProjectOut>(`/projects/${projectId}/restore`).then((r) => r.data),
  remove: (projectId: number) => httpClient.delete<void>(`/projects/${projectId}`).then(() => undefined),

  listEnvironments: (projectId: number) =>
    httpClient.get<EnvironmentOut[]>(`/projects/${projectId}/environments`).then((r) => r.data),
  createEnvironment: (projectId: number, body: Schemas['EnvironmentCreateRequest']) =>
    httpClient.post<EnvironmentOut>(`/projects/${projectId}/environments`, body).then((r) => r.data),
  updateEnvironment: (projectId: number, envId: number, body: Schemas['EnvironmentUpdateRequest']) =>
    httpClient.patch<EnvironmentOut>(`/projects/${projectId}/environments/${envId}`, body).then((r) => r.data),
  deleteEnvironment: (projectId: number, envId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/environments/${envId}`).then(() => undefined),

  listCredentials: (projectId: number) =>
    httpClient.get<CredentialOut[]>(`/projects/${projectId}/credentials`).then((r) => r.data),
  createCredential: (projectId: number, body: Schemas['CredentialCreateRequest']) =>
    httpClient.post<CredentialOut>(`/projects/${projectId}/credentials`, body).then((r) => r.data),
  updateCredential: (projectId: number, credentialId: number, body: Schemas['CredentialUpdateRequest']) =>
    httpClient.patch<CredentialOut>(`/projects/${projectId}/credentials/${credentialId}`, body).then((r) => r.data),
  deleteCredential: (projectId: number, credentialId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/credentials/${credentialId}`).then(() => undefined),

  listTargets: (projectId: number) =>
    httpClient.get<AuthorizedTargetOut[]>(`/projects/${projectId}/targets`).then((r) => r.data),
  createTarget: (projectId: number, body: Schemas['AuthorizedTargetCreateRequest']) =>
    httpClient.post<AuthorizedTargetOut>(`/projects/${projectId}/targets`, body).then((r) => r.data),
  deleteTarget: (projectId: number, targetId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/targets/${targetId}`).then(() => undefined),

  listMembers: (projectId: number) =>
    httpClient.get<ProjectMemberOut[]>(`/projects/${projectId}/members`).then((r) => r.data),
  addMember: (projectId: number, body: Schemas['ProjectMemberAddRequest']) =>
    httpClient.post<ProjectMemberOut>(`/projects/${projectId}/members`, body).then((r) => r.data),
  updateMember: (projectId: number, userId: number, body: Schemas['ProjectMemberUpdateRequest']) =>
    httpClient.patch<ProjectMemberOut>(`/projects/${projectId}/members/${userId}`, body).then((r) => r.data),
  removeMember: (projectId: number, userId: number) =>
    httpClient.delete<void>(`/projects/${projectId}/members/${userId}`).then(() => undefined),
};
