/**
 * 全局页面上下文容器（PageContextProvider）：
 * 供各业务页注册当前资源、选中条目与版本号，供全局 SuperAgent 侧栏展示、增删引用并提交服务端二次鉴权。
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { useLocation } from 'react-router-dom';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export interface ContextReferenceItem {
  key: string;
  resource_type: string;
  resource_id?: number;
  label: string;
  revision?: string | number;
  path?: string;
}

export interface KnowledgeHandoffDraft {
  action_key: string;
  action_label?: string;
  access_mode: 'read_only' | 'draft_generation';
  manifest_digest: string;
  prefilled_prompt: string;
  context_refs: ContextReferenceItem[];
  created_at: number;
}

export interface PageContextRegistration {
  resource_type: string | null;
  resource_ids?: number[];
  selected_resource_ids?: number[];
  resource_revision?: string | number | null;
  allowed_actions?: string[];
  context_reference?: string;
  summary?: string;
}

export interface PageContextState {
  project_id: number | null;
  organization_id: number | null;
  route: string;
  resource_type: string | null;
  resource_ids: number[];
  selected_resource_ids: number[];
  resource_revision: string | number | null;
  allowed_actions: string[];
  context_reference: string;
  summary: string;
  extra_refs: ContextReferenceItem[];
}

interface PageContextValue {
  context: PageContextState;
  panelOpen: boolean;
  panelMaximized: boolean;
  activeTaskId: number | null;
  handoffDraft: KnowledgeHandoffDraft | null;
  setPanelOpen: (open: boolean) => void;
  togglePanel: () => void;
  setPanelMaximized: (max: boolean) => void;
  setActiveTaskId: (taskId: number | null) => void;
  setHandoffDraft: (draft: KnowledgeHandoffDraft | null) => void;
  clearHandoffDraft: () => void;
  registerPageContext: (reg: PageContextRegistration) => void;
  addExtraRef: (item: ContextReferenceItem) => void;
  removeExtraRef: (key: string) => void;
  clearExtraRefs: () => void;
}

const PANEL_KEY = 'atp_superagent_panel_open';
const EMPTY_REG: PageContextRegistration = {
  resource_type: null,
  resource_ids: [],
  selected_resource_ids: [],
  resource_revision: null,
  allowed_actions: ['read'],
  context_reference: '',
  summary: '',
};

const PageContext = createContext<PageContextValue | null>(null);

export function PageContextProvider({ children }: { children: ReactNode }) {
  const { pathname } = useLocation();
  const { projectId, currentProject } = useWorkspace();
  const [reg, setReg] = useState<PageContextRegistration>(EMPTY_REG);
  const [extraRefs, setExtraRefs] = useState<ContextReferenceItem[]>([]);
  const [activeTaskId, setActiveTaskId] = useState<number | null>(null);
  const [handoffDraft, setHandoffDraft] = useState<KnowledgeHandoffDraft | null>(null);
  const [panelMaximized, setPanelMaximized] = useState(false);
  const [panelOpen, setPanelOpenState] = useState<boolean>(() => localStorage.getItem(PANEL_KEY) === 'true');

  // 切换项目或离开业务路由时清理陈旧页面注册，防止跨项目上下文污染
  useEffect(() => {
    setReg(EMPTY_REG);
  }, [pathname, projectId]);

  useEffect(() => {
    setExtraRefs([]);
    setActiveTaskId(null);
    setHandoffDraft(null);
  }, [projectId]);

  const setPanelOpen = useCallback((open: boolean) => {
    localStorage.setItem(PANEL_KEY, open ? 'true' : 'false');
    setPanelOpenState(open);
  }, []);

  const togglePanel = useCallback(() => {
    setPanelOpenState((prev) => {
      const next = !prev;
      localStorage.setItem(PANEL_KEY, next ? 'true' : 'false');
      return next;
    });
  }, []);

  const registerPageContext = useCallback((next: PageContextRegistration) => {
    setReg(next);
  }, []);

  const addExtraRef = useCallback((item: ContextReferenceItem) => {
    setExtraRefs((prev) => (prev.some((x) => x.key === item.key) ? prev : [...prev, item]));
  }, []);

  const removeExtraRef = useCallback((key: string) => {
    setExtraRefs((prev) => prev.filter((x) => x.key !== key));
  }, []);

  const clearExtraRefs = useCallback(() => setExtraRefs([]), []);
  const clearHandoffDraft = useCallback(() => setHandoffDraft(null), []);

  const context = useMemo<PageContextState>(() => ({
    project_id: projectId,
    organization_id: currentProject?.organization_id ?? null,
    route: pathname,
    resource_type: reg.resource_type,
    resource_ids: reg.resource_ids ?? [],
    selected_resource_ids: reg.selected_resource_ids ?? [],
    resource_revision: reg.resource_revision ?? null,
    allowed_actions: reg.allowed_actions ?? ['read'],
    context_reference: reg.context_reference ?? '',
    summary: reg.summary ?? '',
    extra_refs: extraRefs,
  }), [projectId, currentProject?.organization_id, pathname, reg, extraRefs]);

  const value = useMemo<PageContextValue>(() => ({
    context,
    panelOpen,
    panelMaximized,
    activeTaskId,
    handoffDraft,
    setPanelOpen,
    togglePanel,
    setPanelMaximized,
    setActiveTaskId,
    setHandoffDraft,
    clearHandoffDraft,
    registerPageContext,
    addExtraRef,
    removeExtraRef,
    clearExtraRefs,
  }), [context, panelOpen, panelMaximized, activeTaskId, handoffDraft, setPanelOpen, togglePanel, clearHandoffDraft, registerPageContext, addExtraRef, removeExtraRef, clearExtraRefs]);

  return <PageContext.Provider value={value}>{children}</PageContext.Provider>;
}

export function usePageContext(): PageContextValue {
  const ctx = useContext(PageContext);
  if (!ctx) throw new Error('usePageContext 必须在 PageContextProvider 内部调用');
  return ctx;
}

export function useRegisterPageContext(reg: PageContextRegistration, deps: unknown[]) {
  const { registerPageContext } = usePageContext();
  useEffect(() => {
    registerPageContext(reg);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
}
