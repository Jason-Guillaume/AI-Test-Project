/**
 * Allure 报告版本服务端分页抽屉：支持按关键字、包含已清理版本筛选与在线查看/下载。
 */
import { DownloadOutlined, LinkOutlined } from '@ant-design/icons';
import { keepPreviousData, useQuery } from '@tanstack/react-query';
import { App, Button, Drawer, Input, Space, Switch, Table, Tag, Typography } from 'antd';
import { useState } from 'react';
import { reportsApi } from '../api/reportsApi';
import { getErrorMessage, httpClient } from '@/shared/api/httpClient';
import type { Schemas } from '@/shared/api/types';
import { formatDateTime } from '@/shared/lib/formatters';

export function AllureVersionsDrawer({
  projectId,
  open,
  onClose,
}: {
  projectId: number;
  open: boolean;
  onClose: () => void;
}) {
  const { message } = App.useApp();
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(20);
  const [keyword, setKeyword] = useState('');
  const [includeCleaned, setIncludeCleaned] = useState(false);

  const query = useQuery({
    queryKey: ['project', projectId, 'allure-versions-paged', page, pageSize, keyword, includeCleaned],
    queryFn: () =>
      reportsApi.listAllureVersionsPaged(projectId, {
        page,
        page_size: pageSize,
        keyword: keyword.trim() || undefined,
        include_cleaned: includeCleaned,
      }),
    enabled: open && Boolean(projectId),
    placeholderData: keepPreviousData,
  });

  async function openOnline(v: Schemas['AllureVersionOut']) {
    if (!v.report_id) { message.warning('该版本未绑定报告，请直接下载 ZIP 查看'); return; }
    try {
      const share = await reportsApi.share(projectId, v.report_id);
      window.open(
        `${window.location.origin}/api/v1/public/reports/${share.share_token}/allure/${v.id}/view/index.html`,
        '_blank',
        'noopener,noreferrer',
      );
    } catch (err) {
      message.error(getErrorMessage(err, '打开在线 Allure 报告失败'));
    }
  }

  async function downloadZip(v: Schemas['AllureVersionOut']) {
    try {
      const resp = await httpClient.get<Blob>(`/projects/${projectId}/allure-reports/${v.id}/download`, { responseType: 'blob' });
      const url = URL.createObjectURL(resp.data);
      const a = document.createElement('a');
      a.href = url;
      a.download = `allure-v${v.version_no}-${v.id}.zip`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      message.error(getErrorMessage(err, '下载 Allure 归档失败'));
    }
  }

  return (
    <Drawer title={`Allure 报告版本历史 (${query.data?.total ?? 0})`} open={open} onClose={onClose} width={780}>
      <Space direction="vertical" size={12} style={{ width: '100%' }}>
        <Space wrap>
          <Input.Search
            allowClear
            placeholder="搜索报告名称 / 版本说明"
            style={{ width: 240 }}
            value={keyword}
            onChange={(e) => { setKeyword(e.target.value); setPage(1); }}
            onSearch={() => setPage(1)}
          />
          <Space size={6}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>包含已清理版本</Typography.Text>
            <Switch size="small" checked={includeCleaned} onChange={(v) => { setIncludeCleaned(v); setPage(1); }} />
          </Space>
        </Space>

        <Table<Schemas['AllureVersionOut']>
          size="small"
          rowKey="id"
          loading={query.isFetching}
          dataSource={query.data?.items ?? []}
          pagination={{
            current: page,
            pageSize,
            total: query.data?.total ?? 0,
            showSizeChanger: true,
            pageSizeOptions: ['10', '20', '50'],
            showTotal: (t) => `共 ${t} 个 Allure 版本`,
            onChange: (p, ps) => { setPage(p); setPageSize(ps); },
          }}
          columns={[
            { title: '版本', dataIndex: 'version_no', width: 70, render: (v: number) => <Tag color="blue">v{v}</Tag> },
            { title: '报告 ID', dataIndex: 'report_id', width: 85, render: (v: number) => `#${v}` },
            { title: '状态', dataIndex: 'status', width: 95, render: (v: string) => <Tag>{v}</Tag> },
            { title: '创建时间', dataIndex: 'created_at', width: 155, render: (v: string) => formatDateTime(v) },
            {
              title: '操作',
              width: 170,
              render: (_, v) => (
                <Space size={4}>
                  <Button size="small" type="link" icon={<LinkOutlined />} onClick={() => void openOnline(v)}>在线查看</Button>
                  <Button size="small" type="link" icon={<DownloadOutlined />} onClick={() => void downloadZip(v)}>ZIP</Button>
                </Space>
              ),
            },
          ]}
        />
      </Space>
    </Drawer>
  );
}
