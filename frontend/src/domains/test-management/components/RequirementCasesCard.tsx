/**
 * 需求追溯：当前需求直接关联或经测试点关联的用例、测试点是否已有用例覆盖、各用例的最新执行结论；
 * 可从需求或指定测试点直接新建用例（打开用例库共用编辑器并预填关联）。
 */
import { PlusOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Card, Select, Space, Table, Tag, Typography } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { DERIVED_STATUS_LABELS } from '@/domains/test-management/api/executionApi';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { useCaseExecutionSummary } from '@/domains/test-management/hooks/useCaseExecutionSummary';
import type { TestCaseOut } from '@/shared/api/types';

interface PointLite {
  id: number;
  title: string;
}

export function RequirementCasesCard({ projectId, requirementId, points }: { projectId: number; requirementId: number; points: PointLite[] }) {
  const navigate = useNavigate();
  const [pointForNew, setPointForNew] = useState<number | undefined>();
  const cases = useQuery({
    queryKey: ['project', projectId, 'test-cases', 'by-requirement', requirementId],
    queryFn: () => testManagementApi.listCases(projectId, { page: 1, page_size: 100, requirement_id: requirementId }),
  });
  const items = cases.data?.items ?? [];
  const summary = useCaseExecutionSummary(projectId, items.map((c) => c.id)).data ?? {};
  const coveredPoints = new Set(items.map((c) => c.test_point_id).filter(Boolean));
  const uncovered = points.filter((p) => !coveredPoints.has(p.id));
  const createCase = () => {
    const params = new URLSearchParams({ create: '1', requirement_id: String(requirementId) });
    if (pointForNew) params.set('test_point_id', String(pointForNew));
    navigate(`/workspace/test-cases?${params.toString()}`);
  };

  return (
    <Card size="small" title={`关联用例（${cases.data?.total ?? 0}）`}
      extra={(
        <Space>
          <Select allowClear size="small" style={{ width: 200 }} placeholder="可选：指定测试点" value={pointForNew} onChange={setPointForNew}
            options={points.map((p) => ({ value: p.id, label: p.title }))} />
          <Button size="small" icon={<PlusOutlined />} onClick={createCase}>新建用例</Button>
        </Space>
      )}>
      {points.length ? (
        <Typography.Paragraph type={uncovered.length ? 'warning' : 'success'} style={{ marginBottom: 8 }}>
          测试点覆盖：{points.length - uncovered.length} / {points.length}
          {uncovered.length ? `；未覆盖：${uncovered.slice(0, 5).map((p) => p.title).join('、')}${uncovered.length > 5 ? ' 等' : ''}` : ''}
        </Typography.Paragraph>
      ) : null}
      <Table<TestCaseOut> rowKey="id" size="small" loading={cases.isFetching} dataSource={items} pagination={{ pageSize: 10 }}
        locale={{ emptyText: '暂无关联用例' }}
        columns={[
          { title: '编号', width: 120, render: (_, c) => c.external_id || `TC-${c.id}` },
          {
            title: '标题',
            ellipsis: true,
            render: (_, c) => (
              <Button type="link" size="small" style={{ padding: 0 }} onClick={() => navigate(`/workspace/test-cases?case_id=${c.id}`)}>
                {c.title}
              </Button>
            ),
          },
          { title: '测试点', width: 160, ellipsis: true, render: (_, c) => points.find((p) => p.id === c.test_point_id)?.title ?? '直接关联需求' },
          { title: '最新结论', width: 120, render: (_, c) => {
            const d = DERIVED_STATUS_LABELS[summary[c.id]?.derived_status ?? ''];
            return d ? <Tag color={d.color}>{d.label}</Tag> : '—';
          } },
        ]} />
    </Card>
  );
}
