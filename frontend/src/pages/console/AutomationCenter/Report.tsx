/**
 * Allure 原生报告页。保留对所有历史报告与附件的统计查看、趋势对比及安全预览能力，
 * 并展示代码仓库、分支、构建号以及触发目标提交 SHA 与实际检出 SHA 的追溯核对。
 */
import { Alert, Button, Card, Col, Descriptions, Row, Select, Statistic, Table, Tag, Typography } from 'antd';
import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { useParams } from 'react-router-dom';
import { automationApi } from '@/features/automation/api/automation';
import type { AutomationReport } from '@/features/automation/contracts';
import { useConsoleScope } from '@/app/providers/ConsoleScopeProvider';
import { ErrorState, LoadingState, PageContainer } from '@/shared/ui/PageState';
import { sequenceColumn } from '@/shared/lib/sequence';
import { CommitMatchTag, providerLabel, shortSha } from '@/pages/console/AutomationCenter/shared';

/** 单次 Allure 报告、趋势和批次对比。 */
export function ConsoleAutomationReportPage() {
  const { reportId } = useParams();
  const id = Number(reportId);
  const { currentProjectId } = useConsoleScope();
  const [compareId, setCompareId] = useState<number | null>(null);
  const reportQuery = useQuery({
    queryKey: ['automation-report', id],
    queryFn: () => automationApi.getReport(id),
    enabled: Number.isFinite(id),
  });
  const grantQuery = useQuery({
    queryKey: ['automation-report-grant', id],
    queryFn: () => automationApi.grant(id),
    enabled: reportQuery.data?.status === 'READY',
  });
  const trendQuery = useQuery({
    queryKey: ['automation-report-trend', currentProjectId, reportQuery.data?.automation_project_id],
    queryFn: () => automationApi.trend(currentProjectId!, reportQuery.data!.automation_project_id),
    enabled: currentProjectId != null && reportQuery.data != null,
  });
  const compareQuery = useQuery({
    queryKey: ['automation-report-compare', id, compareId],
    queryFn: () => automationApi.compare(id, compareId!),
    enabled: compareId != null && compareId !== id,
  });

  if (reportQuery.isPending) return <LoadingState />;
  if (reportQuery.isError) {
    return (
      <PageContainer>
        <ErrorState error={reportQuery.error} onRetry={reportQuery.refetch} />
      </PageContainer>
    );
  }
  const report = reportQuery.data;
  const actualSha = (report.actual_commit_sha || report.git_commit || '').trim();

  return (
    <PageContainer>
      {report.commit_match_status === 'MISMATCH' && (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 16 }}
          message="实际检出的代码提交与触发目标不一致"
          description={report.checkout_warning || '请核对 Jenkins Job 的代码分支参数与源码管理配置。'}
        />
      )}
      <Row gutter={[16, 12]}>
        <Col xs={8} sm={4}><Statistic title="总数" value={report.total_cases} /></Col>
        <Col xs={8} sm={4}><Statistic title="成功" value={report.passed_cases} /></Col>
        <Col xs={8} sm={4}><Statistic title="失败" value={report.failed_cases} /></Col>
        <Col xs={8} sm={4}><Statistic title="中断" value={report.broken_cases} /></Col>
        <Col xs={8} sm={4}><Statistic title="跳过" value={report.skipped_cases} /></Col>
        <Col xs={8} sm={4}><Statistic title="通过率" value={report.pass_rate} suffix="%" /></Col>
      </Row>
      <Descriptions style={{ marginTop: 16 }} column={{ xs: 1, sm: 2, lg: 3 }}>
        <Descriptions.Item label="项目">{report.automation_project_name}</Descriptions.Item>
        <Descriptions.Item label="来源平台">{providerLabel(report.provider_type)}</Descriptions.Item>
        <Descriptions.Item label="构建号 / 链接">
          {report.external_build_number ? `#${report.external_build_number} ` : ''}
          {report.external_run_url ? (
            <a href={report.external_run_url} target="_blank" rel="noreferrer">
              打开运行
            </a>
          ) : report.external_build_number ? null : (
            '-'
          )}
        </Descriptions.Item>
        <Descriptions.Item label="代码仓库">
          {report.repository_name || report.repository_url || '-'}
        </Descriptions.Item>
        <Descriptions.Item label="所选分支">{report.branch || '-'}</Descriptions.Item>
        <Descriptions.Item label="环境">{report.environment_name || '-'}</Descriptions.Item>
        <Descriptions.Item label="目标提交 SHA">
          {report.expected_commit_sha ? (
            <Typography.Text code copyable={{ text: report.expected_commit_sha }}>
              {shortSha(report.expected_commit_sha)}
            </Typography.Text>
          ) : (
            '-'
          )}
        </Descriptions.Item>
        <Descriptions.Item label="实际检出提交">
          {actualSha ? (
            <>
              <Typography.Text code copyable={{ text: actualSha }}>
                {shortSha(actualSha)}
              </Typography.Text>{' '}
              <CommitMatchTag status={report.commit_match_status} warning={report.checkout_warning} />
            </>
          ) : (
            <Tag color="warning">未回传</Tag>
          )}
        </Descriptions.Item>
        <Descriptions.Item label="耗时">{report.duration_ms ?? '-'} ms</Descriptions.Item>
        <Descriptions.Item label="Allure 趋势">
          {report.history_included ? '已包含 history' : '本次没有 history'}
        </Descriptions.Item>
      </Descriptions>
      <Button style={{ margin: '16px 0' }} href={`/api/v1/automation-reports/${report.id}/download`}>
        下载完整报告
      </Button>
      <Card title="测试套件">
        <Table
          rowKey={(row) => row.name}
          scroll={{ x: 560 }}
          pagination={false}
          dataSource={report.suite_summary}
          columns={[
            sequenceColumn<{ name: string }>(),
            { title: '套件', dataIndex: 'name', className: 'table-record-name' },
            { title: '总数', dataIndex: 'total', width: 72 },
            { title: '成功', dataIndex: 'passed', width: 72 },
            { title: '失败', dataIndex: 'failed', width: 72 },
            { title: '中断', dataIndex: 'broken', width: 72 },
            { title: '跳过', dataIndex: 'skipped', width: 72 },
          ]}
        />
      </Card>
      <Card title="历史趋势" style={{ marginTop: 16 }}>
        <Table<AutomationReport>
          rowKey={(row) => row.id}
          scroll={{ x: 740 }}
          pagination={false}
          dataSource={trendQuery.data || []}
          columns={[
            sequenceColumn<AutomationReport>(),
            { title: '时间', dataIndex: 'created_at', render: (value: string) => new Date(value).toLocaleString() },
            { title: '分支', dataIndex: 'branch' },
            { title: '环境', dataIndex: 'environment_name' },
            {
              title: '实际提交',
              render: (_v, row) => {
                const sha = (row.actual_commit_sha || row.git_commit || '').trim();
                return sha ? <Typography.Text code>{shortSha(sha)}</Typography.Text> : <Tag color="warning">未回传</Tag>;
              },
            },
            { title: '通过率', dataIndex: 'pass_rate', render: (value: number) => `${value}%` },
            { title: '失败', dataIndex: 'failed_cases' },
            { title: '跳过', dataIndex: 'skipped_cases' },
          ]}
        />
      </Card>
      <Card title="与其他批次对比" style={{ marginTop: 16 }}>
        <Select
          allowClear
          placeholder="选择另一份报告"
          style={{ width: 360, maxWidth: '100%', marginBottom: 16 }}
          options={(trendQuery.data || [])
            .filter((item) => item.id !== id)
            .map((item) => ({
              value: item.id,
              label: `#${item.id} ${item.branch} ${new Date(item.created_at).toLocaleString()}`,
            }))}
          onChange={(value) => setCompareId(value ?? null)}
        />
        {compareQuery.data && (
          <Descriptions column={{ xs: 1, sm: 2, lg: 3 }}>
            <Descriptions.Item label="总数变化">{compareQuery.data.delta.total_cases}</Descriptions.Item>
            <Descriptions.Item label="失败变化">{compareQuery.data.delta.failed_cases}</Descriptions.Item>
            <Descriptions.Item label="通过率变化">{compareQuery.data.delta.pass_rate}</Descriptions.Item>
          </Descriptions>
        )}
      </Card>
      <Card title="Allure 报告" style={{ marginTop: 16 }}>
        {grantQuery.data ? (
          <iframe
            title="Allure 报告"
            src={grantQuery.data.index_url}
            sandbox="allow-scripts allow-popups allow-downloads"
            style={{ width: '100%', height: '80vh', border: '1px solid #f0f0f0' }}
          />
        ) : (
          '正在准备报告地址'
        )}
      </Card>
    </PageContainer>
  );
}
