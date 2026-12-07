/**
 * 共享接口目录树组件（Apifox/IDE 风格）：支持 manage（行内 CRUD）与 compact（调试台嵌入）双模式。
 */
import {
  AppstoreOutlined, DeleteOutlined, EditOutlined, FolderAddOutlined,
  FolderOpenOutlined, FolderOutlined, InboxOutlined, MenuFoldOutlined,
  MenuUnfoldOutlined, PlusOutlined, SearchOutlined,
} from '@ant-design/icons';
import { Button, Input, Popconfirm, Skeleton, Tooltip, Tree } from 'antd';
import type { DataNode } from 'antd/es/tree';
import { type Key, type ReactNode, useEffect, useMemo, useRef, useState } from 'react';
import {
  type ApiCollectionTreeItem, type CollectionSelection,
  collectCollectionParentKeys, filterCollectionTree,
} from '@/domains/api-testing/api/apiTestingApi';
import { EmptyState, ErrorState } from '@/shared/components/StateViews';

export interface ApiCollectionTreeProps {
  mode: 'manage' | 'compact';
  treeNodes: ApiCollectionTreeItem[];
  selection: CollectionSelection;
  totalAllApis: number;
  uncategorizedCount: number;
  loading?: boolean;
  error?: unknown;
  onRetry?: () => void;
  onSelect: (next: CollectionSelection) => void;
  onCreateCollection?: (parentId?: number) => void;
  onEditCollection?: (collectionId: number) => void;
  onDeleteCollection?: (collectionId: number) => void;
}

function highlightText(text: string, keyword: string): ReactNode {
  const q = keyword.trim();
  if (!q) return text;
  const escaped = q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return text.split(new RegExp(`(${escaped})`, 'gi')).map((part, idx) =>
    part.toLowerCase() === q.toLowerCase() ? (
      <mark key={`${idx}-${part}`} className="atp-col-tree-mark">{part}</mark>
    ) : part,
  );
}

function renderNodeTooltip(node: ApiCollectionTreeItem): ReactNode {
  const total = node.api_count ?? 0;
  const hasChildren = (node.children?.length ?? 0) > 0;
  const countText =
    node.direct_api_count !== undefined && hasChildren
      ? `共 ${total} 个接口（直属 ${node.direct_api_count}，子目录 ${Math.max(0, total - node.direct_api_count)}）`
      : `共 ${total} 个接口`;
  return (
    <div>
      <div>{node.name}</div>
      {node.description ? <div style={{ opacity: 0.85, fontSize: 12 }}>{node.description}</div> : null}
      <div style={{ opacity: 0.85, fontSize: 12 }}>{countText}</div>
    </div>
  );
}

export function ApiCollectionTree({
  mode, treeNodes, selection, totalAllApis, uncategorizedCount,
  loading = false, error, onRetry, onSelect,
  onCreateCollection, onEditCollection, onDeleteCollection,
}: ApiCollectionTreeProps) {
  const [filterKeyword, setFilterKeyword] = useState('');
  const [expandedKeys, setExpandedKeys] = useState<Key[]>([]);
  const [openDeleteId, setOpenDeleteId] = useState<number | null>(null);
  const knownParentKeysRef = useRef<Set<string>>(new Set());

  const allParentKeys = useMemo(() => collectCollectionParentKeys(treeNodes), [treeNodes]);

  useEffect(() => {
    const currentSet = new Set(allParentKeys);
    const newlyAdded = allParentKeys.filter((k) => !knownParentKeysRef.current.has(k));
    for (const k of Array.from(knownParentKeysRef.current)) {
      if (!currentSet.has(k)) knownParentKeysRef.current.delete(k);
    }
    for (const k of newlyAdded) knownParentKeysRef.current.add(k);
    setExpandedKeys((prev) =>
      newlyAdded.length > 0
        ? Array.from(new Set([...prev.map(String), ...newlyAdded]))
        : prev.filter((k) => currentSet.has(String(k))),
    );
  }, [allParentKeys]);

  const filtered = useMemo(() => filterCollectionTree(treeNodes, filterKeyword), [treeNodes, filterKeyword]);
  const isFiltering = filterKeyword.trim().length > 0;
  const effectiveExpandedKeys = isFiltering ? filtered.expandKeys : expandedKeys;
  const expandedSet = useMemo(() => new Set(effectiveExpandedKeys.map(String)), [effectiveExpandedKeys]);
  const allExpanded = allParentKeys.length > 0 && allParentKeys.every((k) => expandedSet.has(k));
  const selectedId = selection.kind === 'collection' ? selection.id : undefined;

  const treeData = useMemo<DataNode[]>(() => {
    const mapNodes = (nodes: ApiCollectionTreeItem[]): DataNode[] =>
      nodes.map((node) => {
        const keyStr = String(node.id);
        const hasChildren = (node.children?.length ?? 0) > 0;
        const isActive = selectedId === node.id;
        const count = node.api_count ?? 0;
        const FolderIcon = hasChildren && expandedSet.has(keyStr) ? FolderOpenOutlined : FolderOutlined;
        return {
          key: keyStr,
          children: mapNodes(node.children ?? []),
          title: (
            <div className="atp-col-tree-node" data-active={isActive} data-actions-visible={isActive || openDeleteId === node.id}>
              <FolderIcon className="atp-col-tree-icon" />
              <Tooltip placement="right" mouseEnterDelay={0.35} title={renderNodeTooltip(node)}>
                <span className="atp-col-tree-name">{highlightText(node.name, filterKeyword)}</span>
              </Tooltip>
              <span className="atp-col-tree-badge" data-zero={count === 0} data-active={isActive}>{count}</span>
              {mode === 'manage' ? (
                <span className="atp-col-tree-actions" onClick={(e) => e.stopPropagation()}>
                  <Tooltip title="新建子目录">
                    <Button type="text" size="small" icon={<PlusOutlined />} onClick={() => onCreateCollection?.(node.id)} />
                  </Tooltip>
                  <Tooltip title="编辑目录">
                    <Button type="text" size="small" icon={<EditOutlined />} onClick={() => onEditCollection?.(node.id)} />
                  </Tooltip>
                  <Popconfirm
                    title={`确认删除目录「${node.name}」？下属接口将移至未分类。`}
                    open={openDeleteId === node.id}
                    onOpenChange={(open) => setOpenDeleteId(open ? node.id : null)}
                    onConfirm={() => onDeleteCollection?.(node.id)}
                  >
                    <Button type="text" size="small" danger title="删除目录" icon={<DeleteOutlined />} />
                  </Popconfirm>
                </span>
              ) : null}
            </div>
          ),
        };
      });
    return mapNodes(filtered.items);
  }, [filtered.items, selectedId, expandedSet, filterKeyword, mode, openDeleteId, onCreateCollection, onEditCollection, onDeleteCollection]);

  const showUncategorized = uncategorizedCount > 0 || selection.kind === 'uncategorized';

  return (
    <div className="atp-col-tree" data-mode={mode}>
      <div className="atp-col-tree-toolbar">
        <Input
          size="small"
          allowClear
          prefix={<SearchOutlined style={{ color: 'var(--atp-muted)' }} />}
          placeholder="筛选目录名称"
          value={filterKeyword}
          onChange={(e) => setFilterKeyword(e.target.value)}
        />
        <Tooltip title={allExpanded ? '全部收起' : '全部展开'}>
          <Button
            size="small"
            icon={allExpanded ? <MenuFoldOutlined /> : <MenuUnfoldOutlined />}
            disabled={allParentKeys.length === 0 || isFiltering}
            onClick={() => setExpandedKeys(allExpanded ? [] : allParentKeys)}
          />
        </Tooltip>
        {mode === 'manage' && onCreateCollection ? (
          <Tooltip title="新建根目录">
            <Button size="small" icon={<FolderAddOutlined />} onClick={() => onCreateCollection()} />
          </Tooltip>
        ) : null}
      </div>

      <div className="atp-col-tree-fixed">
        <button type="button" className="atp-col-tree-entry" data-active={selection.kind === 'all'} onClick={() => onSelect({ kind: 'all' })}>
          <span className="atp-col-tree-entry-label"><AppstoreOutlined className="atp-col-tree-icon" /><span>全部接口</span></span>
          <span className="atp-col-tree-badge" data-zero={totalAllApis === 0} data-active={selection.kind === 'all'}>{totalAllApis}</span>
        </button>
        {showUncategorized ? (
          <button type="button" className="atp-col-tree-entry" data-active={selection.kind === 'uncategorized'} onClick={() => onSelect({ kind: 'uncategorized' })}>
            <span className="atp-col-tree-entry-label"><InboxOutlined className="atp-col-tree-icon" /><span>未分类接口</span></span>
            <span className="atp-col-tree-badge" data-zero={uncategorizedCount === 0} data-active={selection.kind === 'uncategorized'}>{uncategorizedCount}</span>
          </button>
        ) : null}
      </div>

      <div className="atp-col-tree-scroll">
        {error ? (
          <ErrorState title="目录树加载失败" error={error} onRetry={onRetry} />
        ) : loading && treeNodes.length === 0 ? (
          <Skeleton active paragraph={{ rows: 5 }} title={false} />
        ) : treeNodes.length === 0 ? (
          <EmptyState
            description="暂无接口目录"
            action={mode === 'manage' && onCreateCollection ? (
              <Button size="small" type="primary" icon={<FolderAddOutlined />} onClick={() => onCreateCollection()}>新建目录</Button>
            ) : undefined}
          />
        ) : filtered.items.length === 0 ? (
          <EmptyState
            description={`未找到匹配「${filterKeyword.trim()}」的目录`}
            action={<Button size="small" onClick={() => setFilterKeyword('')}>清空筛选</Button>}
          />
        ) : (
          <Tree
            blockNode
            treeData={treeData}
            expandedKeys={effectiveExpandedKeys}
            selectedKeys={selectedId !== undefined ? [String(selectedId)] : []}
            onExpand={(keys) => { if (!isFiltering) setExpandedKeys(keys); }}
            onSelect={(keys) => {
              const raw = keys[0];
              if (raw === undefined) return;
              const id = Number(raw);
              if (Number.isFinite(id)) onSelect({ kind: 'collection', id });
            }}
          />
        )}
      </div>
    </div>
  );
}
