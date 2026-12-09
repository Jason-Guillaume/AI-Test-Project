/**
 * 多资产与目录级上下文选择浮层（供首页对话、协作工作台和全局助手统一复用）：
 * - 支持跨接口目录树（复用 ApiCollectionTree + 递归开关 + 排除项）、用例、需求、测试点、场景、脚本、缺陷、报告与知识文档多选；
 * - 单选后不自动关闭，提供实时选区摘要（已选数/包含子目录/排除数/索引摘要 + 按需读取）、知识检索模式切换、清空与应用。
 */
import { PlusOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Badge, Button, Divider, Popover, Segmented, Select, Space, Tag, Typography } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { buildScopedPageContext, encodeFolderScopeRef, hydratePickerDraft } from '../api/contextScopeHelpers';
import { ContextPickerApiTab, type SelectedFolderEntry } from './ContextPickerApiTab';
import { ContextPickerAssetList, FLAT_ASSET_SPECS, type FlatAssetKind } from './ContextPickerAssetList';
import { ContextScopePreviewBar } from './ContextScopePreviewBar';
import type { KnowledgeRetrievalMode } from './ConversationSettingsPopover';
import { httpClient } from '@/shared/api/httpClient';
import type { ContextReferenceItem } from '@/shared/context/PageContext';

type PickerCategory = 'api_definition' | FlatAssetKind;

interface ContextPickerPopoverProps {
  projectId: number;
  selectedRefs?: ContextReferenceItem[];
  onAttach: (item: ContextReferenceItem) => void;
  onRemoveRef?: (key: string) => void;
  knowledgeRetrieval?: KnowledgeRetrievalMode;
  knowledgeScopeIds?: number[];
  onKnowledgeChange?: (mode: KnowledgeRetrievalMode, scopeIds: number[]) => void;
}

const CATEGORY_OPTIONS: Array<{ value: PickerCategory; label: string }> = [
  { value: 'api_definition', label: '接口目录' },
  { value: 'test_case', label: '用例' },
  { value: 'requirement', label: '需求' },
  { value: 'test_point', label: '测试点' },
  { value: 'scenario', label: '场景' },
  { value: 'script', label: '脚本' },
  { value: 'defect', label: '缺陷' },
  { value: 'report', label: '报告' },
  { value: 'knowledge_document', label: '知识文档' },
];

export function ContextPickerPopover({
  projectId, selectedRefs = [], onAttach, onRemoveRef,
  knowledgeRetrieval = 'auto', knowledgeScopeIds = [], onKnowledgeChange,
}: ContextPickerPopoverProps) {
  const [open, setOpen] = useState(false);
  const [category, setCategory] = useState<PickerCategory>('api_definition');
  const [draftRefs, setDraftRefs] = useState<Map<string, ContextReferenceItem>>(() => new Map());
  const [draftFolders, setDraftFolders] = useState<Map<number, SelectedFolderEntry>>(() => new Map());
  const [recursive, setRecursive] = useState(true);
  const [excludedApiIds, setExcludedApiIds] = useState<Set<number>>(() => new Set());
  const [draftKbMode, setDraftKbMode] = useState<KnowledgeRetrievalMode>(knowledgeRetrieval);
  const [draftKbIds, setDraftKbIds] = useState<number[]>(knowledgeScopeIds);

  // 切换项目立即清空草稿选区，杜绝跨项目资产泄漏
  useEffect(() => {
    setDraftRefs(new Map());
    setDraftFolders(new Map());
    setExcludedApiIds(new Set());
    setDraftKbIds([]);
  }, [projectId]);

  const basesQuery = useQuery({
    queryKey: ['superagent', projectId, 'picker-knowledge-bases'],
    queryFn: () => httpClient.get<Array<{ id: number; name: string }>>(`/projects/${projectId}/knowledge/bases`).then((r) => r.data),
    enabled: open && draftKbMode === 'restricted',
  });

  function handleOpenChange(nextOpen: boolean) {
    if (nextOpen) {
      const hydrated = hydratePickerDraft(selectedRefs);
      setDraftRefs(hydrated.refs);
      setDraftFolders(hydrated.folders);
      setRecursive(hydrated.recursive);
      setExcludedApiIds(hydrated.excludedApiIds);
      setDraftKbMode(knowledgeRetrieval);
      setDraftKbIds(knowledgeScopeIds);
    }
    setOpen(nextOpen);
  }

  function toggleRef(item: ContextReferenceItem) {
    setDraftRefs((prev) => {
      const next = new Map(prev);
      if (next.has(item.key)) next.delete(item.key); else next.set(item.key, item);
      return next;
    });
  }

  function toggleFolder(folder: SelectedFolderEntry) {
    setDraftFolders((prev) => {
      const next = new Map(prev);
      if (next.has(folder.id)) next.delete(folder.id); else next.set(folder.id, folder);
      return next;
    });
  }

  function toggleExcludeApi(apiId: number) {
    setExcludedApiIds((prev) => {
      const next = new Set(prev);
      if (next.has(apiId)) next.delete(apiId); else next.add(apiId);
      return next;
    });
  }

  function applySelection() {
    const exclList = Array.from(excludedApiIds);
    const targetRefs: ContextReferenceItem[] = [
      ...draftRefs.values(),
      ...Array.from(draftFolders.values()).map((folder) =>
        encodeFolderScopeRef({ projectId, folderId: folder.id, folderName: folder.name, recursive, excludeIds: exclList }),
      ),
    ];
    const targetKeys = new Set(targetRefs.map((r) => r.key));
    if (onRemoveRef) {
      for (const existing of selectedRefs) {
        if (!targetKeys.has(existing.key) || existing.resource_type === 'api_collection') {
          onRemoveRef(existing.key);
        }
      }
    }
    for (const ref of targetRefs) onAttach(ref);
    onKnowledgeChange?.(draftKbMode, draftKbMode === 'restricted' ? draftKbIds : []);
    setOpen(false);
  }

  const totalSelectedCount = draftRefs.size + draftFolders.size;
  const previewPageContext = useMemo(() => {
    if (totalSelectedCount === 0) return null;
    const exclList = Array.from(excludedApiIds);
    const refs: ContextReferenceItem[] = [
      ...draftRefs.values(),
      ...Array.from(draftFolders.values()).map((folder) =>
        encodeFolderScopeRef({ projectId, folderId: folder.id, folderName: folder.name, recursive, excludeIds: exclList }),
      ),
    ];
    return buildScopedPageContext({ extra_refs: refs }, { knowledgeRetrieval: draftKbMode, knowledgeScopeIds: draftKbIds });
  }, [draftFolders, draftKbIds, draftKbMode, draftRefs, excludedApiIds, projectId, recursive, totalSelectedCount]);

  const content = (
    <Space direction="vertical" size={10} style={{ width: category === 'api_definition' ? 600 : 480, maxWidth: '88vw' }}>
      <Segmented<PickerCategory>
        size="small"
        value={category}
        onChange={setCategory}
        options={CATEGORY_OPTIONS}
        style={{ overflowX: 'auto', maxWidth: '100%' }}
      />

      {category === 'api_definition' ? (
        <ContextPickerApiTab
          projectId={projectId}
          active={open}
          selectedRefs={draftRefs}
          selectedFolders={draftFolders}
          recursive={recursive}
          excludedApiIds={excludedApiIds}
          onToggleRef={toggleRef}
          onToggleFolder={toggleFolder}
          onToggleRecursive={setRecursive}
          onToggleExcludeApi={toggleExcludeApi}
        />
      ) : (
        <ContextPickerAssetList
          projectId={projectId}
          assetKind={category as FlatAssetKind}
          active={open}
          selectedRefs={draftRefs}
          onToggleRef={toggleRef}
        />
      )}

      <Divider style={{ margin: '2px 0' }} />

      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <Space size={6}>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>知识库检索</Typography.Text>
          <Segmented<KnowledgeRetrievalMode>
            size="small"
            value={draftKbMode}
            onChange={setDraftKbMode}
            options={[
              { label: '自动', value: 'auto' },
              { label: '限定范围', value: 'restricted' },
              { label: '关闭', value: 'off' },
            ]}
          />
        </Space>
        {draftKbMode === 'restricted' ? (
          <Select<number[]>
            mode="multiple"
            size="small"
            style={{ minWidth: 190, maxWidth: 260 }}
            placeholder="选择允许检索的知识库"
            loading={basesQuery.isPending}
            value={draftKbIds}
            onChange={setDraftKbIds}
            options={(basesQuery.data ?? []).map((kb) => ({ value: kb.id, label: kb.name }))}
          />
        ) : null}
      </div>

      <ContextScopePreviewBar projectId={projectId} pageContext={previewPageContext} enabled={open} />

      <div
        style={{
          display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap',
          padding: '6px 10px', borderRadius: 6, background: 'var(--atp-subtle)', border: '1px solid var(--atp-border)',
        }}
      >
        <Space wrap size={6}>
          <Typography.Text strong style={{ fontSize: 12 }}>已选 {totalSelectedCount} 项</Typography.Text>
          {draftFolders.size > 0 ? (
            <Tag color="blue" style={{ margin: 0, fontSize: 11 }}>
              目录 {draftFolders.size}（{recursive ? '含子目录' : '仅直属'}）
            </Tag>
          ) : null}
          {excludedApiIds.size > 0 ? (
            <Tag color="warning" style={{ margin: 0, fontSize: 11 }}>已排除 {excludedApiIds.size} 项</Tag>
          ) : null}
          <Tag color="cyan" style={{ margin: 0, fontSize: 11 }}>索引摘要 + 按需读取</Tag>
        </Space>
        <Space size={6}>
          <Button size="small" onClick={() => { setDraftRefs(new Map()); setDraftFolders(new Map()); setExcludedApiIds(new Set()); }} disabled={totalSelectedCount === 0}>
            清空
          </Button>
          <Button size="small" type="primary" onClick={applySelection}>应用所选</Button>
        </Space>
      </div>
    </Space>
  );

  return (
    <Popover
      open={open}
      onOpenChange={handleOpenChange}
      trigger="click"
      placement="topLeft"
      title={`多资产与目录上下文（${FLAT_ASSET_SPECS[category as FlatAssetKind]?.label ?? '接口目录树'}）`}
      content={content}
    >
      <Badge count={selectedRefs.length} size="small" offset={[-2, 2]}>
        <Button size="small" icon={<PlusOutlined />} className="atp-pill-button">
          上下文
        </Button>
      </Badge>
    </Popover>
  );
}
