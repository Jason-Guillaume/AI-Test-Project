/**
 * 企业级缺陷公开分享工作台（免登录 /share/defects/:token）：批次概览 KPI、多维筛选、防溢出缺陷表格与详情抽屉反馈闭环。
 */
import { CopyOutlined, ReloadOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { App, Button, Card, Col, Input, Row, Select, Space, Statistic, Table, Tag, Tooltip, Typography } from 'antd';
import { useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import {
  PublicDefectDetailDrawer,
  type PublicDefectItem,
} from '@/domains/defects/components/PublicDefectDetailDrawer';
import {
  DEFECT_CATEGORY_COLOR,
  DEFECT_CATEGORY_LABEL,
  DEFECT_CATEGORY_OPTIONS,
  DEFECT_SEVERITY_OPTIONS,
  DEFECT_STATUSES,
} from '@/domains/defects/constants/defectOptions';
import { queryKeys } from '@/shared/api/queryKeys';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { copyTextWithFallback } from '@/shared/lib/fileDownload';
import { formatDateTime } from '@/shared/lib/formatters';

const WRITEBACK_TAG: Record<string, { color: string; label: string }> = {
  none: { color: 'default', label: '待反馈' },
  pending_review: { color: 'warning', label: '待审核' },
  applied: { color: 'success', label: '已回写' },
  rejected: { color: 'error', label: '已驳回' },
};

export function PublicDefectSharePage() {
  const { token = '' } = useParams();
  const { message } = App.useApp();
  const [keyword, setKeyword] = useState('');
  const [categoryFilter, setCategoryFilter] = useState<string | undefined>(undefined);
  const [severityFilter, setSeverityFilter] = useState<string | undefined>(undefined);
  const [statusFilter, setStatusFilter] = useState<string | undefined>(undefined);
  const [writebackFilter, setWritebackFilter] = useState<string | undefined>(undefined);
  const [activeItem, setActiveItem] = useState<PublicDefectItem | null>(null);

  const shareQuery = useQuery({
    queryKey: queryKeys.defects.publicShare(token),
    queryFn: () => defectsApi.getPublicShare(token),
    enabled: Boolean(token),
  });

  const items = useMemo(() => shareQuery.data?.items ?? [], [shareQuery.data?.items]);
  const stats = useMemo(() => {
    const high = items.filter((i) => i.severity === 'critical' || i.severity === 'high').length;
    const waiting = items.filter((i) => i.writeback_status === 'none').length;
    const submitted = items.filter((i) => i.writeback_status === 'pending_review' || i.writeback_status === 'applied').length;
    return { total: items.length, high, waiting, submitted };
  }, [items]);

  const filteredItems = useMemo(() => {
    const kw = keyword.trim().toLowerCase();
    return items.filter((item) => {
      if (categoryFilter && item.category !== categoryFilter) return false;
      if (severityFilter) {
        if (severityFilter === 'high_or_critical') {
          if (item.severity !== 'critical' && item.severity !== 'high') return false;
        } else if (item.severity !== severityFilter) {
          return false;
        }
      }
      if (statusFilter && item.status !== statusFilter) return false;
      if (writebackFilter) {
        if (writebackFilter === 'submitted_or_applied') {
          if (item.writeback_status !== 'pending_review' && item.writeback_status !== 'applied') return false;
        } else if (item.writeback_status !== writebackFilter) {
          return false;
        }
      }
      if (kw) {
        const hay = `${item.defect_key} ${item.title} ${item.module_name}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
  }, [items, keyword, categoryFilter, severityFilter, statusFilter, writebackFilter]);

  if (shareQuery.isPending) return <LoadingState tip="正在加载公开分享缺陷..." fullHeight />;
  if (shareQuery.isError) return <ErrorState error={shareQuery.error} title="分享链接无效或已过期" />;

  const data = shareQuery.data;
  const resetFilters = () => {
    setKeyword('');
    setCategoryFilter(undefined);
    setSeverityFilter(undefined);
    setStatusFilter(undefined);
    setWritebackFilter(undefined);
  };

  return (
    <div style={{ minHeight: '100vh', background: '#f5f7fa', padding: '20px 24px 40px' }}>
      <div style={{ maxWidth: 1320, margin: '0 auto' }}>
        <Space direction="vertical" size={14} style={{ width: '100%' }}>
          <Card size="small">
            <Row align="middle" justify="space-between" gutter={[12, 12]}>
              <Col>
                <Space size={8} wrap style={{ marginBottom: 4 }}>
                  {data.project_name && <Tag color="processing">项目：{data.project_name}</Tag>}
                  <Tag color={data.require_review_before_writeback ? 'blue' : 'green'}>
                    {data.require_review_before_writeback ? '反馈需测试审核后回写' : '反馈即时受控回写'}
                  </Tag>
                </Space>
                <Typography.Title level={4} style={{ margin: 0 }}>
                  {data.title}
                </Typography.Title>
                <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
                  有效期至：{formatDateTime(data.expires_at)} · 共 {stats.total} 条公开缺陷（仅展示脱敏协作字段）
                </Typography.Text>
              </Col>
              <Col>
                <Space>
                  <Button
                    icon={<CopyOutlined />}
                    onClick={async () => {
                      const ok = await copyTextWithFallback(window.location.href);
                      message[ok ? 'success' : 'warning'](ok ? '已复制当前分享地址' : '复制受限，请手动复制浏览器地址');
                    }}
                  >
                    复制链接
                  </Button>
                  <Button icon={<ReloadOutlined />} loading={shareQuery.isFetching} onClick={() => void shareQuery.refetch()}>
                    刷新
                  </Button>
                </Space>
              </Col>
            </Row>
          </Card>

          <Row gutter={[12, 12]}>
            <Col xs={12} sm={6}>
              <Card size="small" hoverable onClick={resetFilters}>
                <Statistic title="分享缺陷总数" value={stats.total} />
              </Card>
            </Col>
            <Col xs={12} sm={6}>
              <Card size="small" hoverable onClick={() => { resetFilters(); setSeverityFilter('high_or_critical'); }}>
                <Statistic title="致命 / 高严重度" value={stats.high} valueStyle={{ color: '#cf1322' }} />
              </Card>
            </Col>
            <Col xs={12} sm={6}>
              <Card size="small" hoverable onClick={() => { resetFilters(); setWritebackFilter('none'); }}>
                <Statistic title="待反馈" value={stats.waiting} valueStyle={{ color: '#d46b08' }} />
              </Card>
            </Col>
            <Col xs={12} sm={6}>
              <Card size="small" hoverable onClick={() => { resetFilters(); setWritebackFilter('submitted_or_applied'); }}>
                <Statistic title="已提交 / 已回写" value={stats.submitted} valueStyle={{ color: '#389e0d' }} />
              </Card>
            </Col>
          </Row>

          <Card size="small">
            <Space wrap style={{ marginBottom: 12 }}>
              <Input.Search
                allowClear
                placeholder="搜索缺陷编号、标题或模块"
                style={{ width: 240 }}
                value={keyword}
                onChange={(e) => setKeyword(e.target.value)}
              />
              <Select
                allowClear
                placeholder="归类"
                style={{ width: 110 }}
                value={categoryFilter}
                onChange={setCategoryFilter}
                options={DEFECT_CATEGORY_OPTIONS.map(({ value, label }) => ({ value, label }))}
              />
              <Select
                allowClear
                placeholder="严重度"
                style={{ width: 105 }}
                value={severityFilter}
                onChange={setSeverityFilter}
                options={[{ value: 'high_or_critical', label: '致命 / 高' }, ...DEFECT_SEVERITY_OPTIONS]}
              />
              <Select
                allowClear
                placeholder="当前状态"
                style={{ width: 115 }}
                value={statusFilter}
                onChange={setStatusFilter}
                options={DEFECT_STATUSES.map((s) => ({ value: s, label: s }))}
              />
              <Select
                allowClear
                placeholder="反馈状态"
                style={{ width: 115 }}
                value={writebackFilter}
                onChange={setWritebackFilter}
                options={[
                  { value: 'submitted_or_applied', label: '已提交/已回写' },
                  ...Object.entries(WRITEBACK_TAG).map(([value, meta]) => ({ value, label: meta.label })),
                ]}
              />
              <Button onClick={resetFilters}>重置</Button>
            </Space>

            <Table<PublicDefectItem>
              size="small"
              rowKey="share_item_id"
              loading={shareQuery.isFetching}
              dataSource={filteredItems}
              scroll={{ x: 1120 }}
              pagination={{ defaultPageSize: 20, showSizeChanger: true, showTotal: (t) => `共 ${t} 条` }}
              columns={[
                {
                  title: '编号',
                  dataIndex: 'defect_key',
                  width: 175,
                  ellipsis: { showTitle: false },
                  render: (v: string) => (
                    <Tooltip title={v}>
                      <Tag style={{ marginInlineEnd: 0, maxWidth: '100%', overflow: 'hidden', textOverflow: 'ellipsis', fontVariantNumeric: 'tabular-nums' }}>
                        {v}
                      </Tag>
                    </Tooltip>
                  ),
                },
                {
                  title: '缺陷标题',
                  dataIndex: 'title',
                  minWidth: 260,
                  ellipsis: true,
                  render: (v: string, r) => (
                    <Typography.Link onClick={() => setActiveItem(r)}>{v}</Typography.Link>
                  ),
                },
                { title: '所属模块', dataIndex: 'module_name', width: 145, ellipsis: true, render: (v: string) => v || '—' },
                {
                  title: '归类',
                  dataIndex: 'category',
                  width: 95,
                  render: (v: string) => v ? <Tag color={DEFECT_CATEGORY_COLOR[v] ?? 'default'}>{DEFECT_CATEGORY_LABEL[v] ?? v}</Tag> : '—',
                },
                { title: '严重度', dataIndex: 'severity', width: 85, render: (v: string) => <StatusTag value={v} /> },
                { title: '优先级', dataIndex: 'priority', width: 75, render: (v: string) => <StatusTag value={v} /> },
                { title: '当前状态', dataIndex: 'status', width: 95, render: (v: string) => <StatusTag value={v} /> },
                {
                  title: '反馈状态',
                  dataIndex: 'writeback_status',
                  width: 100,
                  render: (v: string) => {
                    const meta = WRITEBACK_TAG[v] ?? WRITEBACK_TAG.none;
                    return <Tag color={meta.color}>{meta.label}</Tag>;
                  },
                },
                {
                  title: '操作',
                  width: 130,
                  fixed: 'right',
                  render: (_, r) => (
                    <Space size={0}>
                      <Button size="small" type="link" onClick={() => setActiveItem(r)}>详情</Button>
                      <Button size="small" type="link" onClick={() => setActiveItem(r)}>提交反馈</Button>
                    </Space>
                  ),
                },
              ]}
            />
          </Card>
        </Space>
      </div>

      <PublicDefectDetailDrawer
        token={token}
        item={activeItem}
        requireReview={data.require_review_before_writeback}
        onClose={() => setActiveItem(null)}
        onFeedbackSubmitted={() => void shareQuery.refetch()}
      />
    </div>
  );
}
