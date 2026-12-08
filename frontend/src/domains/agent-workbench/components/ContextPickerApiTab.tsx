/**
 * 多资产选择器的接口目录树标签页：
 * 直接复用 ApiCollectionTree（compact 只读模式），支持目录级递归挂载、单接口多选与目录内排除项控制。
 */
import { Checkbox, Input, Pagination, Space, Spin, Switch, Tag, Typography } from 'antd';
import { useEffect, useMemo, useRef, useState } from 'react';
import {
  apiTestingApi,
  calcTotalAllApis,
  selectionToQueryParams,
  type CollectionSelection,
} from '@/domains/api-testing/api/apiTestingApi';
import { ApiCollectionTree } from '@/domains/api-testing/components/ApiCollectionTree';
import type { ApiDefinitionOut, Schemas } from '@/shared/api/types';
import type { ContextReferenceItem } from '@/shared/context/PageContext';

type CollectionTreeNode = Schemas['ApiCollectionTreeNode'];

export interface SelectedFolderEntry {
  id: number;
  name: string;
}

interface ContextPickerApiTabProps {
  projectId: number;
  active: boolean;
  selectedRefs: Map<string, ContextReferenceItem>;
  selectedFolders: Map<number, SelectedFolderEntry>;
  recursive: boolean;
  excludedApiIds: Set<number>;
  onToggleRef: (item: ContextReferenceItem) => void;
  onToggleFolder: (folder: SelectedFolderEntry) => void;
  onToggleRecursive: (val: boolean) => void;
  onToggleExcludeApi: (apiId: number) => void;
}

function findNodeById(nodes: CollectionTreeNode[], id: number): CollectionTreeNode | null {
  for (const node of nodes) {
    if (node.id === id) return node;
    const child = findNodeById(node.children ?? [], id);
    if (child) return child;
  }
  return null;
}

export function ContextPickerApiTab({
  projectId, active, selectedRefs, selectedFolders, recursive, excludedApiIds,
  onToggleRef, onToggleFolder, onToggleRecursive, onToggleExcludeApi,
}: ContextPickerApiTabProps) {
  const [treeNodes, setTreeNodes] = useState<CollectionTreeNode[]>([]);
  const [treeLoading, setTreeLoading] = useState(false);
  const [treeError, setTreeError] = useState<unknown>(null);
  const [uncategorizedCount, setUncategorizedCount] = useState(0);
  const [selection, setSelection] = useState<CollectionSelection>({ kind: 'all' });
  const [keyword, setKeyword] = useState('');
  const [page, setPage] = useState(1);
  const [apis, setApis] = useState<ApiDefinitionOut[]>([]);
  const [apisTotal, setApisTotal] = useState(0);
  const [apisLoading, setApisLoading] = useState(false);

  const treeSeqRef = useRef(0);
  const apiSeqRef = useRef(0);

  useEffect(() => {
    setSelection({ kind: 'all' });
    setKeyword('');
    setPage(1);
    setApis([]);
    setApisTotal(0);
  }, [projectId]);

  useEffect(() => {
    if (!active) return;
    const seq = ++treeSeqRef.current;
    setTreeLoading(true);
    setTreeError(null);
    void Promise.all([
      apiTestingApi.getCollectionTree(projectId),
      apiTestingApi.listApis(projectId, { page: 1, page_size: 1, uncategorized: true }),
    ])
      .then(([nodes, uncat]) => {
        if (treeSeqRef.current !== seq) return;
        setTreeNodes(nodes ?? []);
        setUncategorizedCount(uncat.total ?? 0);
      })
      .catch((err) => {
        if (treeSeqRef.current === seq) setTreeError(err);
      })
      .finally(() => {
        if (treeSeqRef.current === seq) setTreeLoading(false);
      });
  }, [active, projectId]);

  useEffect(() => {
    if (!active) return;
    const seq = ++apiSeqRef.current;
    setApisLoading(true);
    void apiTestingApi
      .listApis(projectId, {
        ...selectionToQueryParams(selection),
        page,
        page_size: 10,
        keyword: keyword.trim() || undefined,
      })
      .then((res) => {
        if (apiSeqRef.current !== seq) return;
        setApis(res.items ?? []);
        setApisTotal(res.total ?? 0);
      })
      .catch(() => {
        if (apiSeqRef.current === seq) { setApis([]); setApisTotal(0); }
      })
      .finally(() => {
        if (apiSeqRef.current === seq) setApisLoading(false);
      });
  }, [active, keyword, page, projectId, selection]);

  const totalAllApis = useMemo(() => calcTotalAllApis(treeNodes, uncategorizedCount), [treeNodes, uncategorizedCount]);
  const activeFolderNode = selection.kind === 'collection' ? findNodeById(treeNodes, selection.id) : null;
  const activeFolderSelected = activeFolderNode ? selectedFolders.has(activeFolderNode.id) : false;

  return (
    <div style={{ display: 'grid', gridTemplateColumns: '215px 1fr', gap: 10, minHeight: 280 }}>
      <div style={{ borderRight: '1px solid var(--atp-border)', paddingRight: 8, maxHeight: 300, overflow: 'auto' }}>
        <ApiCollectionTree
          mode="compact"
          treeNodes={treeNodes}
          selection={selection}
          totalAllApis={totalAllApis}
          uncategorizedCount={uncategorizedCount}
          loading={treeLoading}
          error={treeError}
          onSelect={(next) => { setSelection(next); setPage(1); }}
        />
      </div>

      <Space direction="vertical" size={8} style={{ width: '100%' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          {activeFolderNode ? (
            <Checkbox
              checked={activeFolderSelected}
              onChange={() => onToggleFolder({ id: activeFolderNode.id, name: activeFolderNode.name })}
            >
              <Typography.Text strong style={{ fontSize: 12.5 }}>
                挂载目录「{activeFolderNode.name}」({activeFolderNode.api_count ?? 0})
              </Typography.Text>
            </Checkbox>
          ) : (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              点击左侧目录可整目录挂载，或在下方多选接口
            </Typography.Text>
          )}
          <Space size={4}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>包含子目录</Typography.Text>
            <Switch size="small" checked={recursive} onChange={onToggleRecursive} aria-label="包含子目录" />
          </Space>
        </div>

        <Input.Search
          size="small"
          allowClear
          placeholder="搜索接口名称或路径…"
          value={keyword}
          onChange={(e) => { setKeyword(e.target.value); setPage(1); }}
        />

        <div style={{ maxHeight: 210, overflow: 'auto', border: '1px solid var(--atp-border)', borderRadius: 6, padding: 6 }}>
          {apisLoading ? (
            <div style={{ textAlign: 'center', padding: 18 }}><Spin size="small" /></div>
          ) : apis.length === 0 ? (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>当前目录下暂无匹配接口</Typography.Text>
          ) : (
            <Space direction="vertical" size={4} style={{ width: '100%' }}>
              {apis.map((api) => {
                const refKey = `api_definition:${api.id}`;
                const isExcluded = activeFolderSelected && excludedApiIds.has(api.id);
                const isChecked = activeFolderSelected ? !isExcluded : selectedRefs.has(refKey);
                return (
                  <div key={api.id} style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 6 }}>
                    <Checkbox
                      checked={isChecked}
                      onChange={() => {
                        if (activeFolderSelected) {
                          onToggleExcludeApi(api.id);
                        } else {
                          onToggleRef({
                            key: refKey,
                            resource_type: 'api_definition',
                            resource_id: api.id,
                            label: `接口 · ${api.method} ${api.name || api.path}`,
                            revision: api.version,
                          });
                        }
                      }}
                    >
                      <Space size={4}>
                        <Tag color="blue" style={{ margin: 0, fontSize: 11 }}>{api.method}</Tag>
                        <Typography.Text style={{ fontSize: 12 }} ellipsis>{api.name || api.path}</Typography.Text>
                      </Space>
                    </Checkbox>
                    {isExcluded ? <Tag color="warning" style={{ margin: 0, fontSize: 11 }}>已排除</Tag> : null}
                  </div>
                );
              })}
            </Space>
          )}
        </div>

        {apisTotal > 10 ? (
          <Pagination
            size="small"
            simple
            current={page}
            pageSize={10}
            total={apisTotal}
            onChange={setPage}
          />
        ) : null}
      </Space>
    </div>
  );
}
