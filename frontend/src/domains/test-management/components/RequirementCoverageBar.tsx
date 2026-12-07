/**
 * 需求当前版本质量覆盖看板（C6）：
 * 将设计关联、审核进度、执行覆盖与当前版本验证通过率明确分离，分母为 0 展示 N/A，支持按环境筛选与追溯直达。
 */
import { useQuery } from '@tanstack/react-query';
import { Card, Col, Row, Select, Space, Statistic, Tag, Typography } from 'antd';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { executionApi } from '@/domains/test-management/api/executionApi';
import { httpClient } from '@/shared/api/httpClient';
import type { Schemas } from '@/shared/api/types';

function formatRate(val: number | null | undefined): string {
  return val === null || val === undefined ? 'N/A' : `${val.toFixed(1)}%`;
}

export function RequirementCoverageBar({ projectId }: { projectId: number }) {
  const [envId, setEnvId] = useState<number | undefined>(undefined);

  const envs = useQuery({
    queryKey: ['project', projectId, 'environments'],
    queryFn: () => httpClient.get<Schemas['EnvironmentOut'][]>(`/projects/${projectId}/environments`).then((r) => r.data),
  });

  const cov = useQuery({
    queryKey: ['project', projectId, 'requirement-coverage', envId ?? 'all'],
    queryFn: () => executionApi.requirementCoverage(projectId, 30, envId ?? null),
  });

  const data = cov.data;

  return (
    <Card
      size="small"
      loading={cov.isPending}
      title={(
        <Space size={8} wrap>
          <span>当前版本覆盖率口径</span>
          <Tag color="blue">近 30 天</Tag>
          {data?.needs_reverification_cases ? (
            <Tag color="orange">{data.needs_reverification_cases} 条用例需重新验证</Tag>
          ) : null}
        </Space>
      )}
      extra={(
        <Space size={10} wrap>
          <Select
            allowClear
            size="small"
            style={{ width: 170 }}
            placeholder="全部环境"
            value={envId}
            onChange={(v) => setEnvId(v)}
            options={(envs.data ?? []).map((e) => ({ value: e.id, label: e.name }))}
          />
          <Link to="/workspace/execution-records">执行记录</Link>
          <Link to="/workspace/defects">缺陷管理</Link>
        </Space>
      )}
    >
      <Row gutter={[12, 12]}>
        <Col xs={12} md={6}>
          <Statistic
            title="需求设计覆盖"
            value={formatRate(data?.requirement_coverage_rate)}
            suffix={<Typography.Text type="secondary" style={{ fontSize: 12 }}>({data?.covered_requirements ?? 0}/{data?.total_requirements ?? 0})</Typography.Text>}
          />
        </Col>
        <Col xs={12} md={6}>
          <Statistic
            title="测试点设计覆盖"
            value={formatRate(data?.point_coverage_rate)}
            suffix={<Typography.Text type="secondary" style={{ fontSize: 12 }}>({data?.covered_points ?? 0}/{data?.total_points ?? 0})</Typography.Text>}
          />
        </Col>
        <Col xs={12} md={6}>
          <Statistic
            title="活跃用例执行率"
            value={formatRate(data?.execution_rate)}
            suffix={<Typography.Text type="secondary" style={{ fontSize: 12 }}>({data?.executed_cases ?? 0}/{data?.total_cases ?? 0})</Typography.Text>}
          />
        </Col>
        <Col xs={12} md={6}>
          <Statistic
            title="当前版本验证通过率"
            value={formatRate(data?.verified_pass_rate)}
            suffix={<Typography.Text type="secondary" style={{ fontSize: 12 }}>({data?.verified_pass_cases ?? 0}/{data?.total_cases ?? 0})</Typography.Text>}
          />
        </Col>
      </Row>
      <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginTop: 8 }}>
        分母：{data?.denominator ?? '未删除且未归档的活跃需求、测试点与测试用例（分母为 0 显示 N/A）'}；已审核用例 {data?.approved_cases ?? 0} 条，全部当前版本通过的需求 {data?.verified_requirements ?? 0} 条。
      </Typography.Text>
    </Card>
  );
}
