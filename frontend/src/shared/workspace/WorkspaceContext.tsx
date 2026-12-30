/**
 * 工作区上下文：统一维护当前选中的组织与项目，并持久化到本地存储。
 * 切换项目时自动同步当前组织并刷新项目维度缓存，避免各业务页面各自维护项目下拉状态。
 */
import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { httpClient } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { OrganizationOut, Paginated, ProjectOut } from '@/shared/api/types';
import { useAuth } from '@/shared/auth/AuthContext';

const PROJECT_STORAGE_KEY = 'atp_v2_active_project_id';
const ORG_STORAGE_KEY = 'atp_v2_active_org_id';

async function loadDirectory<T>(url: string) {
  const items: T[] = [];
  for (let page = 1; ; page++) {
    const { data } = await httpClient.get<Paginated<T>>(url, { params: { page, page_size: 100 } });
    items.push(...data.items);
    if (items.length >= data.total || !data.items.length) return items;
  }
}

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
  projectGuard: React.MutableRefObject<(() => boolean) | null>;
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
  const { pathname } = useLocation();
  const needsProjects = /^[/]admin[/](agents|skills|tools|teams|mcp)$/.test(pathname);
  const needsOrgs = pathname === '/admin/projects' || pathname === '/admin/models';
  const { user, ready } = useAuth();
  const projectGuard = React.useRef<(() => boolean) | null>(null);
  const queryClient = useQueryClient();
  const [selectedOrgId, setSelectedOrgId] = useState<number | null>(() => readStoredId(ORG_STORAGE_KEY));
  const [selectedProjectId, setSelectedProjectId] = useState<number | null>(() =>
    readStoredId(PROJECT_STORAGE_KEY),
  );

  const orgsQuery = useQuery({
    queryKey: ['organizations', 'directory', user?.id],
    queryFn: () => loadDirectory<OrganizationOut>('/organizations'),
    enabled: Boolean(user?.is_admin && needsOrgs),
  });

  const projectsQuery = useQuery({
    queryKey: ['projects', needsProjects ? 'directory' : 'initial', user?.id],
    queryFn: () => needsProjects ? loadDirectory<ProjectOut>('/projects') :
      httpClient.get<Paginated<ProjectOut>>('/projects', { params: { page: 1, page_size: 1 } }).then(r => r.data.items),
    enabled: Boolean(user && (needsProjects || !selectedProjectId)),
  });
  const selected = useQuery({
    queryKey: [...queryKeys.projects.detail(selectedProjectId ?? 0), user?.id],
    queryFn: () => httpClient.get<ProjectOut>(`/projects/${selectedProjectId}`).then(r => r.data),
    enabled: Boolean(user && selectedProjectId),
    retry: false,
    staleTime: 0,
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
    if (!selectedProjectId && (projectsQuery.isPending || projectsQuery.isError)) return;
    const validProject = selectedProjectId ? selected.data : projects[0];
    if (!validProject || validProject.archived_at || selected.isError) return;
    if (validProject.id !== selectedProjectId) {
      setSelectedProjectId(validProject.id);
      localStorage.setItem(PROJECT_STORAGE_KEY, String(validProject.id));
    }
    if (validProject.id !== selectedProjectId || selectedOrgId === null || (!needsOrgs && validProject.organization_id !== selectedOrgId)) {
      setSelectedOrgId(validProject.organization_id);
      localStorage.setItem(ORG_STORAGE_KEY, String(validProject.organization_id));
    }
  }, [user, ready, projectsQuery.isPending, projectsQuery.isError, selected.data, selected.isError, projects, selectedProjectId, selectedOrgId, needsOrgs]);

  useEffect(() => {
    if (organizations.length === 0 || selectedOrgId !== null) return;
    const first = organizations[0];
    setSelectedOrgId(first.id);
    localStorage.setItem(ORG_STORAGE_KEY, String(first.id));
  }, [organizations, selectedOrgId]);

  const setProjectId = useCallback(
    (id: number) => {
      if (projectGuard.current && !projectGuard.current()) return;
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

  const currentProject = user && !selected.isError && !selected.data?.archived_at
    ? selected.data ?? null : null;
  const unavailable = Boolean(selectedProjectId && (selected.isError || selected.data?.archived_at));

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
      projectError: unavailable ? new Error('当前项目不可用，请重试或重新选择项目') : !selectedProjectId ? projectsQuery.error : null,
      loading: Boolean(user) && (selectedProjectId ? selected.isPending : projectsQuery.isPending || projects.length > 0),
      setOrgId,
      projectGuard,
      setProjectId,
      refreshWorkspace,
    }),
    [
      user,
      organizations,
      projects,
      currentOrg,
      currentProject,
      selectedProjectId,
      projectsQuery.isPending,
      projectsQuery.error,
      unavailable,
      selected.isPending,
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
