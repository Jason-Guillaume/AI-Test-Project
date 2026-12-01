/**
 * 工作区上下文：统一维护当前选中的组织与项目，并持久化到本地存储。
 * 切换项目时自动同步当前组织并刷新项目维度缓存，避免各业务页面各自维护项目下拉状态。
 */
import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { httpClient } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { OrganizationOut, Paginated, ProjectOut } from '@/shared/api/types';
import { useAuth } from '@/shared/auth/AuthContext';

const PROJECT_STORAGE_KEY = 'atp_v2_active_project_id';
const ORG_STORAGE_KEY = 'atp_v2_active_org_id';

interface WorkspaceContextValue {
  organizations: OrganizationOut[];
  projects: ProjectOut[];
  currentOrg: OrganizationOut | null;
  currentProject: ProjectOut | null;
  orgId: number | null;
  projectId: number | null;
  loading: boolean;
  projectError: unknown;
  setOrgId: (id: number) => void;
  setProjectId: (id: number) => void;
  refreshWorkspace: () => Promise<void>;
}

const WorkspaceContext = createContext<WorkspaceContextValue | null>(null);

function readStoredId(key: string): number | null {
  const raw = localStorage.getItem(key);
  if (!raw) return null;
  const parsed = Number(raw);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
}

export function WorkspaceProvider({ children }: { children: React.ReactNode }) {
  const { user, ready } = useAuth();
  const queryClient = useQueryClient();
  const [selectedOrgId, setSelectedOrgId] = useState<number | null>(() => readStoredId(ORG_STORAGE_KEY));
  const [selectedProjectId, setSelectedProjectId] = useState<number | null>(() =>
    readStoredId(PROJECT_STORAGE_KEY),
  );

  const orgsQuery = useQuery({
    queryKey: queryKeys.organizations.list({ page: 1, page_size: 100 }),
    queryFn: () =>
      httpClient
        .get<Paginated<OrganizationOut>>('/organizations', { params: { page: 1, page_size: 100 } })
        .then((r) => r.data.items),
    enabled: Boolean(user?.is_admin),
  });

  const projectsQuery = useQuery({
    queryKey: queryKeys.projects.list({ page: 1, page_size: 100 }),
    queryFn: () =>
      httpClient
        .get<Paginated<ProjectOut>>('/projects', { params: { page: 1, page_size: 100 } })
        .then((r) => r.data.items),
    enabled: Boolean(user),
  });

  const organizations = useMemo(() => (user?.is_admin ? orgsQuery.data ?? [] : []), [user?.is_admin, orgsQuery.data]);
  const projects = useMemo(
    () => (user ? (projectsQuery.data ?? []).filter((p) => !p.archived_at) : []),
    [user, projectsQuery.data],
  );

  useEffect(() => {
    if (!user) {
      if (!ready) return;
      setSelectedProjectId(null);
      setSelectedOrgId(null);
      localStorage.removeItem(PROJECT_STORAGE_KEY);
      localStorage.removeItem(ORG_STORAGE_KEY);
      return;
    }
    if (projectsQuery.isPending || projectsQuery.isError) return;
    if (projects.length === 0) {
      if (selectedProjectId !== null) {
        setSelectedProjectId(null);
        localStorage.removeItem(PROJECT_STORAGE_KEY);
      }
      return;
    }
    const validProject = projects.find((p) => p.id === selectedProjectId) ?? projects[0];
    if (validProject.id !== selectedProjectId) {
      setSelectedProjectId(validProject.id);
      localStorage.setItem(PROJECT_STORAGE_KEY, String(validProject.id));
    }
    if (validProject.id !== selectedProjectId || selectedOrgId === null) {
      setSelectedOrgId(validProject.organization_id);
      localStorage.setItem(ORG_STORAGE_KEY, String(validProject.organization_id));
    }
  }, [user, ready, projectsQuery.isPending, projectsQuery.isError, projects, selectedProjectId, selectedOrgId]);

  useEffect(() => {
    if (organizations.length === 0 || selectedOrgId !== null) return;
    const first = organizations[0];
    setSelectedOrgId(first.id);
    localStorage.setItem(ORG_STORAGE_KEY, String(first.id));
  }, [organizations, selectedOrgId]);

  const setProjectId = useCallback(
    (id: number) => {
      setSelectedProjectId(id);
      localStorage.setItem(PROJECT_STORAGE_KEY, String(id));
      const matched = projects.find((p) => p.id === id);
      if (matched) {
        setSelectedOrgId(matched.organization_id);
        localStorage.setItem(ORG_STORAGE_KEY, String(matched.organization_id));
      }
      void queryClient.invalidateQueries({ queryKey: ['project', id] });
    },
    [projects, queryClient],
  );

  const setOrgId = useCallback((id: number) => {
    setSelectedOrgId(id);
    localStorage.setItem(ORG_STORAGE_KEY, String(id));
  }, []);

  const refreshWorkspace = useCallback(async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: queryKeys.organizations.all }),
      queryClient.invalidateQueries({ queryKey: queryKeys.projects.all }),
    ]);
  }, [queryClient]);

  const currentProject = useMemo(
    () => projects.find((p) => p.id === selectedProjectId) ?? projects[0] ?? null,
    [projects, selectedProjectId],
  );

  const currentOrg = useMemo(
    () =>
      organizations.find((o) => o.id === (selectedOrgId ?? currentProject?.organization_id)) ??
      organizations[0] ??
      null,
    [organizations, currentProject, selectedOrgId],
  );

  const value = useMemo<WorkspaceContextValue>(
    () => ({
      organizations,
      projects,
      currentOrg,
      currentProject,
      orgId: currentOrg?.id ?? null,
      projectId: currentProject?.id ?? null,
      projectError: projectsQuery.error,
      loading: Boolean(user) && (projectsQuery.isPending || (Boolean(user?.is_admin) && orgsQuery.isPending)),
      setOrgId,
      setProjectId,
      refreshWorkspace,
    }),
    [
      user,
      organizations,
      projects,
      currentOrg,
      currentProject,
      orgsQuery.isPending,
      projectsQuery.isPending,
      projectsQuery.error,
      setOrgId,
      setProjectId,
      refreshWorkspace,
    ],
  );

  return <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>;
}

export function useWorkspace(): WorkspaceContextValue {
  const ctx = useContext(WorkspaceContext);
  if (!ctx) {
    throw new Error('useWorkspace 必须在 WorkspaceProvider 内使用');
  }
  return ctx;
}
