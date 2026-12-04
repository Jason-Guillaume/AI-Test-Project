/**
 * 接口目录侧边栏：集合嵌套树（带计数）+ 服务端分页接口列表 + 关键词/方法筛选与快捷复制/删除。
 */
import { CopyOutlined, DeleteOutlined } from '@ant-design/icons';
import { Button, Card, Input, List, Pagination, Popconfirm, Select, Space, Tree, Typography } from 'antd';
import type { DataNode } from 'antd/es/tree';
import { useMemo } from 'react';
import type { ApiDefinitionOut, Schemas } from '@/shared/api/types';
import { EmptyState } from '@/shared/components/StateViews';
import { MethodTag } from '@/shared/components/StatusTag';

function mapCollectionTree(nodes: Schemas['ApiCollectionTreeNode'][]): DataNode[] {
  return nodes.map((node) => ({
    key: String(node.id),
    title: `${node.name} (${node.api_count ?? 0})`,
    children: mapCollectionTree(node.children ?? []),
  }));
}

interface ApiDirectorySidebarProps {
  collectionTree: Schemas['ApiCollectionTreeNode'][];
  selectedCollectionId?: number;
  apis: ApiDefinitionOut[];
  total: number;
  page: number;
  pageSize: number;
  loading: boolean;
  selectedApiId?: number;
  methodFilter?: string;
  onSelectCollection: (collectionId?: number) => void;
  onSearch: (keyword: string) => void;
  onMethodFilterChange: (method?: string) => void;
  onPageChange: (page: number, pageSize: number) => void;
  onSelectApi: (api: ApiDefinitionOut) => void;
  onCloneApi: (apiId: number) => void;
  onDeleteApi: (apiId: number) => void;
}

export function ApiDirectorySidebar({
  collectionTree,
  selectedCollectionId,
  apis,
  total,
  page,
  pageSize,
  loading,
  selectedApiId,
  methodFilter,
  onSelectCollection,
  onSearch,
  onMethodFilterChange,
  onPageChange,
  onSelectApi,
  onCloneApi,
  onDeleteApi,
}: ApiDirectorySidebarProps) {
  const treeData = useMemo<DataNode[]>(
    () => [{ key: 'all', title: '全部接口目录', children: mapCollectionTree(collectionTree) }],
    [collectionTree],
  );

  return (
    <Card size="small" title={`接口目录 (${total})`}>
      <Space direction="vertical" size={8} style={{ width: '100%' }}>
        <Input.Search
          size="small"
          allowClear
          placeholder="服务端检索名称或路径"
          onSearch={onSearch}
        />
        <Select
          size="small"
          allowClear
          style={{ width: '100%' }}
          placeholder="按 HTTP 方法筛选"
          value={methodFilter}
          onChange={onMethodFilterChange}
          options={['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map((m) => ({ value: m, label: m }))}
        />
        <Tree
          defaultExpandAll
          blockNode
          treeData={treeData}
          selectedKeys={[selectedCollectionId ? String(selectedCollectionId) : 'all']}
          onSelect={([key]) => {
            const k = String(key ?? 'all');
            onSelectCollection(k === 'all' ? undefined : Number(k));
          }}
        />
        {apis.length > 0 ? (
          <List
            size="small"
            loading={loading}
            dataSource={apis}
            renderItem={(item) => {
              const active = item.id === selectedApiId;
              return (
                <List.Item
                  style={{
                    cursor: 'pointer',
                    padding: '6px 8px',
                    borderRadius: 6,
                    background: active ? 'var(--ant-color-primary-bg)' : undefined,
                  }}
                  onClick={() => onSelectApi(item)}
                  actions={[
                    <Button
                      key="clone"
                      type="text"
                      size="small"
                      title="复制接口"
                      icon={<CopyOutlined />}
                      onClick={(e) => {
                        e.stopPropagation();
                        onCloneApi(item.id);
                      }}
                    />,
                    <Popconfirm
                      key="del"
                      title="确认将此接口软删除至回收站？"
                      onConfirm={(e) => {
                        e?.stopPropagation();
                        onDeleteApi(item.id);
                      }}
                    >
                      <Button
                        type="text"
                        size="small"
                        danger
                        title="删除接口"
                        icon={<DeleteOutlined />}
                        onClick={(e) => e.stopPropagation()}
                      />
                    </Popconfirm>,
                  ]}
                >
                  <Space direction="vertical" size={0} style={{ minWidth: 0, width: '100%' }}>
                    <Space size={4} style={{ width: '100%' }}>
                      <MethodTag method={item.method} />
                      <Typography.Text ellipsis style={{ maxWidth: 150, fontWeight: active ? 600 : 400 }}>
                        {item.name}
                      </Typography.Text>
                    </Space>
                    <Typography.Text type="secondary" ellipsis style={{ fontSize: 11, maxWidth: 195 }}>
                      {item.path}
                    </Typography.Text>
                  </Space>
                </List.Item>
              );
            }}
          />
        ) : (
          <EmptyState description="当前条件下暂无接口定义" />
        )}
        {total > pageSize && (
          <Pagination
            size="small"
            simple
            current={page}
            pageSize={pageSize}
            total={total}
            onChange={onPageChange}
          />
        )}
      </Space>
    </Card>
  );
}
