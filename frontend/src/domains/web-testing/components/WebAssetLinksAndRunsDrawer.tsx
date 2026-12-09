/**
 * Web UI 资产关联业务用例 & 执行历史/证据产物抽屉：
 * - 关联用例 Tab：展示引用影响、已绑定用例列表、新增绑定与解绑；
 * - 执行历史 Tab：服务端分页展示每次 Playwright 执行记录、截图/Trace/诊断日志下载链接。
 */
import { DeleteOutlined, DownloadOutlined, LinkOutlined, PlayCircleOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Drawer, Popconfirm, Select, Space, Table, Tabs, Tag, Typography } from 'antd';
import { useState } from 'react';
import {
  webTestingApi,
  type ExecutionLinkOut,
  type WebUiAssetOut,
  type WebUiAssetRunOut,
} from '../api/webTestingApi';
import { getErrorMessage, httpClient } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

interface WebAssetLinksAndRunsDrawerProps {
  projectId: number;
  asset: WebUiAssetOut | null;
  initialTab: 'links' | 'runs';
  onClose: () => void;
  onRunAsset?: (asset: WebUiAssetOut) => void;
}

export function WebAssetLinksAndRunsDrawer({
  projectId, asset, initialTab, onClose, onRunAsset,
}: WebAssetLinksAndRunsDrawerProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [activeTab, setActiveTab] = useState<'links' | 'runs'>(initialTab);
  const [selectedCaseId, setSelectedCaseId] = useState<number | undefined>(undefined);
  const [coverageRole, setCoverageRole] = useState<'partial' | 'full'>('partial');
  const [runsPage, setRunsPage] = useState(1);

  const assetId = asset?.id ?? 0;

  const refsQuery = useQuery({
    queryKey: queryKeys.webTesting.assetReferences(projectId, assetId),
    queryFn: () => webTestingApi.getAssetReferences(projectId, assetId),
    enabled: Boolean(asset),
  });

  const linksQuery = useQuery({
    queryKey: queryKeys.webTesting.assetLinks(projectId, assetId),
    queryFn: () => webTestingApi.listAssetLinks(projectId, assetId),
    enabled: Boolean(asset),
  });

  const casesQuery = useQuery({
    queryKey: ['project', projectId, 'web-asset-bind-cases'],
    queryFn: () =>
      httpClient
        .get<{ items: Array<{ id: number; case_code?: string; title: string }> }>(
          `/projects/${projectId}/test-cases`,
          { params: { page: 1, page_size: 100 } },
        )
        .then((r) => r.data.items ?? []),
    enabled: Boolean(asset),
  });

  const runsQuery = useQuery({
    queryKey: queryKeys.webTesting.assetRuns(projectId, assetId, { page: runsPage, page_size: 10 }),
    queryFn: () => webTestingApi.listAssetRuns(projectId, assetId, { page: runsPage, page_size: 10 }),
    enabled: Boolean(asset),
  });

  const bindMutation = useMutation({
    mutationFn: () =>
      webTestingApi.bindAssetCase(projectId, assetId, {
        case_id: selectedCaseId!,
        coverage_role: coverageRole,
        is_required: false,
        note: 'Web UI 自动化资产关联',
      }),
    onSuccess: () => {
      message.success('已关联业务测试用例');
      setSelectedCaseId(undefined);
      void queryClient.invalidateQueries({ queryKey: queryKeys.webTesting.assetLinks(projectId, assetId) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.webTesting.assetReferences(projectId, assetId) });
    },
    onError: (err) => message.error(getErrorMessage(err)),
  });

  const unbindMutation = useMutation({
    mutationFn: (linkId: number) => webTestingApi.unbindAssetCase(projectId, assetId, linkId),
    onSuccess: () => {
      message.success('已解除业务用例关联');
      void queryClient.invalidateQueries({ queryKey: queryKeys.webTesting.assetLinks(projectId, assetId) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.webTesting.assetReferences(projectId, assetId) });
    },
    onError: (err) => message.error(getErrorMessage(err)),
  });

  return (
    <Drawer
      title={asset ? `UI 资产详情 · ${asset.name} (v${asset.version})` : 'UI 资产详情'}
      open={Boolean(asset)}
      onClose={onClose}
      width={760}
      extra={
        asset && onRunAsset ? (
          <Button type="primary" size="small" icon={<PlayCircleOutlined />} onClick={() => onRunAsset(asset)}>
            打开并执行
          </Button>
        ) : null
      }
    >
      {asset ? (
        <Tabs
          activeKey={activeTab}
          onChange={(k) => setActiveTab(k as 'links' | 'runs')}
          items={[
            {
              key: 'links',
              label: `关联业务用例 (${linksQuery.data?.length ?? 0})`,
              children: (
                <Space direction="vertical" size={12} style={{ width: '100%' }}>
                  {refsQuery.data ? (
                    <Space wrap size={8}>
                      <Tag color="blue">关联用例 {refsQuery.data.bound_case_count}</Tag>
                      <Tag color="cyan">有效链接 {refsQuery.data.active_link_count}</Tag>
                      <Tag color="purple">近期执行 {refsQuery.data.recent_run_count}</Tag>
                    </Space>
                  ) : null}
                  <Card size="small" title="新增业务用例关联">
                    <Space wrap>
                      <Select
                        showSearch
                        optionFilterProp="label"
                        placeholder="选择业务测试用例"
                        style={{ width: 320 }}
                        value={selectedCaseId}
                        onChange={setSelectedCaseId}
                        loading={casesQuery.isPending}
                        options={(casesQuery.data ?? []).map((c) => ({
                          value: c.id,
                          label: `${c.case_code ? `[${c.case_code}] ` : ''}${c.title} (#${c.id})`,
                        }))}
                      />
                      <Select
                        value={coverageRole}
                        onChange={setCoverageRole}
                        style={{ width: 120 }}
                        options={[
                          { value: 'partial', label: '部分覆盖' },
                          { value: 'full', label: '完整覆盖' },
                        ]}
                      />
                      <Button
                        type="primary"
                        icon={<LinkOutlined />}
                        disabled={!selectedCaseId}
                        loading={bindMutation.isPending}
                        onClick={() => bindMutation.mutate()}
                      >
                        关联用例
                      </Button>
                    </Space>
                  </Card>
                  <Table<ExecutionLinkOut>
                    size="small"
                    rowKey="id"
                    loading={linksQuery.isPending}
                    dataSource={linksQuery.data ?? []}
                    pagination={false}
                    columns={[
                      { title: '链接 ID', dataIndex: 'id', width: 80 },
                      { title: '业务用例 ID', dataIndex: 'case_id', width: 110, render: (v: number) => `#${v}` },
                      { title: '覆盖角色', dataIndex: 'coverage_role', width: 100, render: (v: string) => <Tag color="blue">{v}</Tag> },
                      { title: '备注', dataIndex: 'note', ellipsis: true },
                      {
                        title: '操作',
                        width: 80,
                        render: (_, row) => (
                          <Popconfirm title="确认解除此用例关联？" onConfirm={() => unbindMutation.mutate(row.id)}>
                            <Button size="small" type="link" danger icon={<DeleteOutlined />}>解绑</Button>
                          </Popconfirm>
                        ),
                      },
                    ]}
                  />
                </Space>
              ),
            },
            {
              key: 'runs',
              label: `执行历史与证据 (${runsQuery.data?.total ?? 0})`,
              children: (
                <Table<WebUiAssetRunOut>
                  size="small"
                  rowKey="run_id"
                  loading={runsQuery.isPending}
                  dataSource={runsQuery.data?.items ?? []}
                  pagination={{
                    current: runsPage,
                    pageSize: 10,
                    total: runsQuery.data?.total ?? 0,
                    onChange: setRunsPage,
                  }}
                  columns={[
                    { title: 'Run ID', dataIndex: 'run_id', width: 80, render: (v: number) => `#${v}` },
                    { title: '状态', dataIndex: 'status', width: 96, render: (v: string) => <StatusTag value={v} /> },
                    { title: '浏览器', dataIndex: 'browser', width: 88, render: (v: string) => <Tag>{v}</Tag> },
                    { title: '版本', dataIndex: 'asset_version', width: 68, render: (v: number | null) => (v ? `v${v}` : '—') },
                    {
                      title: '截图 / Trace / 日志产物',
                      key: 'artifacts',
                      render: (_, r) => {
                        const ids = r.artifact_ids ?? [];
                        if (ids.length === 0) return <Typography.Text type="secondary">无产物</Typography.Text>;
                        return (
                          <Space wrap size={4}>
                            {ids.map((aid) => (
                              <Button
                                key={aid}
                                size="small"
                                type="link"
                                style={{ padding: 0 }}
                                icon={<DownloadOutlined />}
                                href={`/api/v1/projects/${projectId}/artifacts/${aid}/download`}
                                target="_blank"
                              >
                                产物 #{aid}
                              </Button>
                            ))}
                          </Space>
                        );
                      },
                    },
                    { title: '执行时间', dataIndex: 'created_at', width: 150, render: (v: string | null) => formatDateTime(v) },
                  ]}
                />
              ),
            },
          ]}
        />
      ) : null}
    </Drawer>
  );
}
