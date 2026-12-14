/**
 * 知识中心 URL 查询状态同步 Hook：
 * 管理 tab / base / doc / ver / sec / ev，支持浏览器前进后退、显式 'all' 哨兵与项目切换清理。
 */
import { useCallback, useEffect, useMemo, useRef } from 'react';
import { useSearchParams } from 'react-router-dom';

export type KnowledgeCenterTab = 'overview' | 'browse' | 'documents' | 'retrieval' | 'settings';

const VALID_TABS = new Set<KnowledgeCenterTab>([
  'overview', 'browse', 'documents', 'retrieval', 'settings',
]);

function parsePositiveInt(raw: string | null): number | undefined {
  if (!raw) return undefined;
  const parsed = Number.parseInt(raw, 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : undefined;
}

export interface KnowledgeUrlState {
  tab: KnowledgeCenterTab;
  baseMode: 'unset' | 'all' | 'specific';
  baseId?: number;
  baseSelectValue: number | 'all';
  docId?: number;
  version?: number;
  sectionId?: number;
  evidenceId?: string;
  setTab: (next: KnowledgeCenterTab) => void;
  setBase: (next: number | 'all' | undefined) => void;
  applyDefaultBaseIfUnset: (defaultBaseId: number) => void;
  selectDocument: (docId?: number, opts?: { version?: number; sectionId?: number; openBrowse?: boolean }) => void;
  selectSection: (sectionId?: number) => void;
  selectVersion: (version?: number) => void;
  selectEvidence: (evidenceId?: string) => void;
  openBrowseWithDocument: (docId: number, sectionId?: number) => void;
}

export function useKnowledgeUrlState(projectId: number | null): KnowledgeUrlState {
  const [searchParams, setSearchParams] = useSearchParams();
  const prevProjectIdRef = useRef<number | null>(projectId);

  const tabRaw = searchParams.get('tab') as KnowledgeCenterTab | null;
  const tab: KnowledgeCenterTab = tabRaw && VALID_TABS.has(tabRaw) ? tabRaw : 'overview';

  const baseRaw = searchParams.get('base');
  const parsedBaseId = parsePositiveInt(baseRaw);
  const baseMode: 'unset' | 'all' | 'specific' =
    baseRaw === 'all' ? 'all' : parsedBaseId ? 'specific' : 'unset';
  const baseId = baseMode === 'specific' ? parsedBaseId : undefined;
  const baseSelectValue: number | 'all' = baseId ?? 'all';

  const docId = parsePositiveInt(searchParams.get('doc'));
  const version = parsePositiveInt(searchParams.get('ver'));
  const sectionId = parsePositiveInt(searchParams.get('sec'));
  const evidenceId = searchParams.get('ev') || undefined;

  useEffect(() => {
    if (prevProjectIdRef.current !== null && projectId !== prevProjectIdRef.current) {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          for (const key of ['base', 'doc', 'ver', 'sec', 'ev']) next.delete(key);
          return next;
        },
        { replace: true },
      );
    }
    prevProjectIdRef.current = projectId;
  }, [projectId, setSearchParams]);

  const mutateParams = useCallback(
    (updater: (next: URLSearchParams) => void, replace = false) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          updater(next);
          return next;
        },
        { replace },
      );
    },
    [setSearchParams],
  );

  const setTab = useCallback((nextTab: KnowledgeCenterTab) => {
    mutateParams((n) => n.set('tab', nextTab));
  }, [mutateParams]);

  const setBase = useCallback((nextBase: number | 'all' | undefined) => {
    mutateParams((n) => {
      n.set('base', nextBase === 'all' || nextBase === undefined ? 'all' : String(nextBase));
      for (const k of ['doc', 'ver', 'sec', 'ev']) n.delete(k);
    });
  }, [mutateParams]);

  const applyDefaultBaseIfUnset = useCallback((defaultBaseId: number) => {
    setSearchParams(
      (prev) => {
        if (prev.get('base')) return prev;
        const next = new URLSearchParams(prev);
        next.set('base', String(defaultBaseId));
        return next;
      },
      { replace: true },
    );
  }, [setSearchParams]);

  const selectDocument = useCallback(
    (nextDocId?: number, opts?: { version?: number; sectionId?: number; openBrowse?: boolean }) => {
      mutateParams((n) => {
        if (opts?.openBrowse) n.set('tab', 'browse');
        if (nextDocId) n.set('doc', String(nextDocId)); else n.delete('doc');
        if (opts?.version) n.set('ver', String(opts.version)); else n.delete('ver');
        if (opts?.sectionId) n.set('sec', String(opts.sectionId)); else n.delete('sec');
        n.delete('ev');
      });
    },
    [mutateParams],
  );

  const selectSection = useCallback((nextSectionId?: number) => {
    mutateParams((n) => {
      if (nextSectionId) n.set('sec', String(nextSectionId)); else n.delete('sec');
      n.delete('ev');
    });
  }, [mutateParams]);

  const selectVersion = useCallback((nextVersion?: number) => {
    mutateParams((n) => {
      if (nextVersion) n.set('ver', String(nextVersion)); else n.delete('ver');
      n.delete('sec');
      n.delete('ev');
    });
  }, [mutateParams]);

  const selectEvidence = useCallback((nextEvidenceId?: string) => {
    mutateParams((n) => {
      if (nextEvidenceId) n.set('ev', nextEvidenceId); else n.delete('ev');
    });
  }, [mutateParams]);

  const openBrowseWithDocument = useCallback(
    (nextDocId: number, nextSectionId?: number) => {
      selectDocument(nextDocId, { sectionId: nextSectionId, openBrowse: true });
    },
    [selectDocument],
  );

  return useMemo(
    () => ({
      tab, baseMode, baseId, baseSelectValue, docId, version, sectionId, evidenceId,
      setTab, setBase, applyDefaultBaseIfUnset, selectDocument, selectSection,
      selectVersion, selectEvidence, openBrowseWithDocument,
    }),
    [
      tab, baseMode, baseId, baseSelectValue, docId, version, sectionId, evidenceId,
      setTab, setBase, applyDefaultBaseIfUnset, selectDocument, selectSection,
      selectVersion, selectEvidence, openBrowseWithDocument,
    ],
  );
}
