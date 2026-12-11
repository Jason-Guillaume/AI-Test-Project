/**
 * 自动化脚本工作区草稿保护与同名上传防覆盖 Hook。
 */
import { App, Input, Space, Typography } from 'antd';
import { useEffect, useMemo, useRef, useState } from 'react';
import type { ScriptFileNode } from '../api/scriptWorkspaceApi';
import type { OpenScriptTab } from './useScriptWorkspace';

function collectExistingPaths(nodes: ScriptFileNode[], out = new Set<string>()): Set<string> {
  for (const node of nodes) {
    if (node.node_type !== 'dir') out.add(node.path);
    if (node.children?.length) collectExistingPaths(node.children, out);
  }
  return out;
}

function suggestUniqueFileName(fileName: string, existing: Set<string>): string {
  const dot = fileName.lastIndexOf('.');
  const base = dot > 0 ? fileName.slice(0, dot) : fileName;
  const ext = dot > 0 ? fileName.slice(dot) : '';
  let idx = 1;
  let candidate = `${base}_copy${ext}`;
  while (existing.has(candidate)) {
    idx += 1;
    candidate = `${base}_copy${idx}${ext}`;
  }
  return candidate;
}

interface SavePayload {
  rel_path: string;
  content: string;
  expected_sha256?: string | null;
  note?: string;
}

export function useScriptDraftGuards(opts: {
  localProjectId: number;
  tabs: OpenScriptTab[];
  files: ScriptFileNode[];
  onSwitchProject: (nextId: number) => void;
  onSave: (payload: SavePayload) => void;
  onSaveAsync: (payload: SavePayload) => Promise<unknown>;
}) {
  const { message, modal } = App.useApp();
  const [switchProjectTarget, setSwitchProjectTarget] = useState<number | null>(null);
  const [savingBeforeSwitch, setSavingBeforeSwitch] = useState(false);
  const renameInputRef = useRef('');

  const dirtyTabs = useMemo(() => opts.tabs.filter((t) => t.content !== t.savedContent), [opts.tabs]);
  const hasAnyDirty = dirtyTabs.length > 0;
  const existingPaths = useMemo(() => collectExistingPaths(opts.files), [opts.files]);

  useEffect(() => {
    if (!hasAnyDirty) return;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = '';
    };
    window.addEventListener('beforeunload', onBeforeUnload);
    return () => window.removeEventListener('beforeunload', onBeforeUnload);
  }, [hasAnyDirty]);

  const handleSelectLocalProject = (nextId: number) => {
    if (nextId === opts.localProjectId) return;
    if (hasAnyDirty) {
      setSwitchProjectTarget(nextId);
      return;
    }
    opts.onSwitchProject(nextId);
  };

  const handleSaveAndSwitchProject = async () => {
    if (switchProjectTarget === null) return;
    setSavingBeforeSwitch(true);
    try {
      for (const tab of dirtyTabs) {
        await opts.onSaveAsync({ rel_path: tab.path, content: tab.content, expected_sha256: tab.sha256 });
      }
      opts.onSwitchProject(switchProjectTarget);
      setSwitchProjectTarget(null);
    } finally {
      setSavingBeforeSwitch(false);
    }
  };

  const handleDiscardAndSwitchProject = () => {
    if (switchProjectTarget !== null) opts.onSwitchProject(switchProjectTarget);
    setSwitchProjectTarget(null);
  };

  const handleUploadScript = (file: File) => {
    if (file.size > 2 * 1024 * 1024) {
      message.warning('单脚本文件大小不能超过 2MB');
      return false;
    }
    void file.text().then((content) => {
      if (!existingPaths.has(file.name)) {
        opts.onSave({ rel_path: file.name, content, expected_sha256: null, note: `上传脚本 ${file.name}` });
        return;
      }
      const suggested = suggestUniqueFileName(file.name, existingPaths);
      renameInputRef.current = suggested;
      modal.confirm({
        title: `脚本「${file.name}」已存在`,
        content: (
          <Space direction="vertical" size={8} style={{ width: '100%' }}>
            <Typography.Text>请选择直接覆盖原文件，或以新文件名保存避免覆盖：</Typography.Text>
            <Input
              defaultValue={suggested}
              placeholder="输入新文件名（如 test_copy.py）"
              onChange={(e) => { renameInputRef.current = e.target.value.trim(); }}
            />
          </Space>
        ),
        okText: '重命名上传',
        cancelText: '覆盖原文件',
        closable: true,
        onOk: () => {
          const nextName = renameInputRef.current || suggested;
          opts.onSave({ rel_path: nextName, content, expected_sha256: null, note: `重命名上传脚本 ${nextName}` });
        },
        onCancel: (close) => {
          if (typeof close === 'function') close();
          const openMatch = opts.tabs.find((t) => t.path === file.name);
          opts.onSave({ rel_path: file.name, content, expected_sha256: openMatch?.sha256 ?? null, note: `覆盖上传脚本 ${file.name}` });
        },
      });
    });
    return false;
  };

  return {
    dirtyTabs,
    switchProjectTarget,
    savingBeforeSwitch,
    cancelSwitchProject: () => setSwitchProjectTarget(null),
    handleSelectLocalProject,
    handleSaveAndSwitchProject,
    handleDiscardAndSwitchProject,
    handleUploadScript,
  };
}
