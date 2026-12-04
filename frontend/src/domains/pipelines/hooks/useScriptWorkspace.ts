/**
 * 自动化脚本工作区核心状态与真实接口编排 Hook。
 * 统一维护本地项目选择、文件树、多标签内容与保存/重命名/删除/全文搜索/受控运行状态。
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App } from 'antd';
import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  scriptWorkspaceApi,
  type ScriptRunOut,
  type ScriptSearchMatchOut,
} from '../api/scriptWorkspaceApi';
import { getErrorMessage } from '@/shared/api/httpClient';

export interface OpenScriptTab {
  path: string;
  content: string;
  savedContent: string;
  sha256: string | null;
  revision: number;
}

export function useScriptWorkspace(projectId: number) {
  const { message, modal } = App.useApp();
  const queryClient = useQueryClient();

  const [selectedLocalId, setSelectedLocalId] = useState<number>();
  const [tabs, setTabs] = useState<OpenScriptTab[]>([]);
  const [activePath, setActivePath] = useState<string | null>(null);
  const [searchMatches, setSearchMatches] = useState<ScriptSearchMatchOut[] | null>(null);
  const [lastRun, setLastRun] = useState<ScriptRunOut | null>(null);

  const localProjectsQuery = useQuery({
    queryKey: ['project', projectId, 'local-projects'],
    queryFn: () => scriptWorkspaceApi.listLocalProjects(projectId),
  });

  const localProjects = useMemo(() => localProjectsQuery.data ?? [], [localProjectsQuery.data]);
  const localProjectId = useMemo(
    () => (localProjects.some((p) => p.id === selectedLocalId) ? selectedLocalId : localProjects[0]?.id) ?? 0,
    [localProjects, selectedLocalId],
  );

  useEffect(() => {
    setTabs([]);
    setActivePath(null);
    setSearchMatches(null);
    setLastRun(null);
  }, [projectId, localProjectId]);

  const filesQuery = useQuery({
    queryKey: ['project', projectId, 'script-files', localProjectId],
    queryFn: () => scriptWorkspaceApi.listFiles(projectId, localProjectId),
    enabled: Boolean(localProjectId),
  });

  const activeTab = useMemo(() => tabs.find((t) => t.path === activePath) ?? null, [tabs, activePath]);
  const isDirty = Boolean(activeTab && activeTab.content !== activeTab.savedContent);

  const openFile = useCallback(
    async (relPath: string, forceReload = false) => {
      if (!localProjectId) return;
      if (!forceReload && tabs.some((t) => t.path === relPath)) {
        setActivePath(relPath);
        return;
      }
      try {
        const file = await scriptWorkspaceApi.readFile(projectId, localProjectId, relPath);
        setTabs((prev) => {
          const nextTab: OpenScriptTab = {
            path: file.rel_path,
            content: file.content,
            savedContent: file.content,
            sha256: file.sha256,
            revision: file.latest_revision,
          };
          return prev.some((t) => t.path === file.rel_path)
            ? prev.map((t) => (t.path === file.rel_path ? nextTab : t))
            : [...prev, nextTab];
        });
        setActivePath(file.rel_path);
      } catch (err) {
        message.error(getErrorMessage(err, '读取脚本文件失败'));
      }
    },
    [localProjectId, projectId, tabs, message],
  );

  const saveMutation = useMutation({
    mutationFn: (payload: { rel_path: string; content: string; expected_sha256?: string | null; note?: string }) =>
      scriptWorkspaceApi.saveFile(projectId, localProjectId, {
        rel_path: payload.rel_path,
        content: payload.content,
        expected_sha256: payload.expected_sha256,
        change_note: payload.note ?? '脚本工作区保存',
      }),
    onSuccess: (saved, vars) => {
      message.success(`已保存 ${saved.rel_path}（r${saved.revision_no}）`);
      setTabs((prev) => {
        const nextTab: OpenScriptTab = {
          path: saved.rel_path,
          content: vars.content,
          savedContent: vars.content,
          sha256: saved.sha256,
          revision: saved.revision_no,
        };
        return prev.some((t) => t.path === saved.rel_path)
          ? prev.map((t) => (t.path === saved.rel_path ? nextTab : t))
          : [...prev, nextTab];
      });
      setActivePath(saved.rel_path);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'script-files', localProjectId] });
    },
    onError: (err) => message.error(getErrorMessage(err, '保存失败，请检查文件版本冲突')),
  });

  const renameMutation = useMutation({
    mutationFn: ({ oldPath, newPath }: { oldPath: string; newPath: string }) =>
      scriptWorkspaceApi.renameFile(projectId, localProjectId, oldPath, newPath),
    onSuccess: (res) => {
      message.success(`已重命名为 ${res.new_path}`);
      setTabs((prev) => prev.map((t) => (t.path === res.old_path ? { ...t, path: res.new_path } : t)));
      if (activePath === res.old_path) setActivePath(res.new_path);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'script-files', localProjectId] });
    },
    onError: (err) => message.error(getErrorMessage(err, '重命名失败')),
  });

  const deleteMutation = useMutation({
    mutationFn: (relPath: string) => scriptWorkspaceApi.deleteFile(projectId, localProjectId, relPath),
    onSuccess: (res) => {
      message.success(`已删除 ${res.rel_path}`);
      setTabs((prev) => {
        const rest = prev.filter((t) => t.path !== res.rel_path);
        if (activePath === res.rel_path) setActivePath(rest[0]?.path ?? null);
        return rest;
      });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'script-files', localProjectId] });
    },
    onError: (err) => message.error(getErrorMessage(err, '删除失败')),
  });

  const searchMutation = useMutation({
    mutationFn: (query: string) => scriptWorkspaceApi.searchFiles(projectId, localProjectId, query),
    onSuccess: (res) => setSearchMatches(res.matches ?? []),
    onError: (err) => message.error(getErrorMessage(err, '全文搜索失败')),
  });

  const runMutation = useMutation({
    mutationFn: (relPath: string) => scriptWorkspaceApi.runScript(projectId, localProjectId, { rel_path: relPath }),
    onSuccess: (res) => {
      setLastRun(res);
      message.info(`脚本执行结束，退出码：${res.exit_code}`);
    },
    onError: (err) => message.error(getErrorMessage(err, '运行脚本失败')),
  });

  const updateActiveContent = useCallback(
    (next: string) => {
      if (!activePath) return;
      setTabs((prev) => prev.map((t) => (t.path === activePath ? { ...t, content: next } : t)));
    },
    [activePath],
  );

  const closeTab = useCallback(
    (targetKey: string) => {
      const target = tabs.find((t) => t.path === targetKey);
      const performClose = () => {
        setTabs((prev) => {
          const next = prev.filter((t) => t.path !== targetKey);
          if (activePath === targetKey) setActivePath(next[next.length - 1]?.path ?? null);
          return next;
        });
      };
      if (target && target.content !== target.savedContent) {
        modal.confirm({
          title: '存在未保存的脚本修改',
          content: `关闭 ${target.path} 将丢弃尚未保存的内容，是否继续？`,
          okText: '放弃修改并关闭',
          okButtonProps: { danger: true },
          cancelText: '取消',
          onOk: performClose,
        });
        return;
      }
      performClose();
    },
    [activePath, modal, tabs],
  );

  return {
    localProjectsQuery, localProjects, localProjectId, setSelectedLocalId,
    filesQuery, tabs, activePath, setActivePath, activeTab, isDirty,
    searchMatches, setSearchMatches, lastRun,
    openFile, updateActiveContent, closeTab,
    saveMutation, renameMutation, deleteMutation, searchMutation, runMutation,
  };
}
