/**
 * 脚本受控执行结果面板组件：展示退出码、耗时、关联运行记录/报告跳转及 stdout/stderr 日志。
 */
import { FileTextOutlined, LinkOutlined } from '@ant-design/icons';
import { Card, Descriptions, Space, Tabs, Tag, Typography } from 'antd';
import { Link } from 'react-router-dom';
import type { ScriptRunOut } from '../api/scriptWorkspaceApi';
import { EmptyState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDuration } from '@/shared/lib/formatters';

export interface ScriptRunResultPanelProps {
  running: boolean;
  result: ScriptRunOut | null;
  relPath: string | null;
}

export function ScriptRunResultPanel({ running, result, relPath }: ScriptRunResultPanelProps) {
  return (
    <Card
      size="small"
      title={
        <Space size={8}>
          <FileTextOutlined />
          <span>脚本执行结果</span>
          {relPath ? <Typography.Text type="secondary" style={{ fontSize: 12 }}>{relPath}</Typography.Text> : null}
          {result ? <StatusTag value={result.status} /> : null}
        </Space>
      }
      extra={
        result ? (
          <Space size={10}>
            <Link to={`/workspace/execution-records?runId=${result.run_id}`}>
              <LinkOutlined /> 执行记录 #{result.run_id}
            </Link>
            <Link to={`/workspace/reports?reportId=${result.report_id}`}>
              <LinkOutlined /> 测试报告 #{result.report_id}
            </Link>
          </Space>
        ) : null
      }
    >
      {running ? (
        <LoadingState tip="正在受控本地 Runner 中运行脚本..." />
      ) : !result ? (
        <EmptyState description="点击顶部「运行脚本」在受控本地沙箱执行当前打开的脚本文件。" />
      ) : (
        <Space direction="vertical" className="atp-full-width" size={8}>
          <Descriptions size="small" column={4}>
            <Descriptions.Item label="退出码">
              <Tag color={result.exit_code === 0 ? 'success' : 'error'}>{result.exit_code}</Tag>
            </Descriptions.Item>
            <Descriptions.Item label="耗时">{formatDuration(result.duration_ms)}</Descriptions.Item>
            <Descriptions.Item label="Run / Job">
              #{result.run_id} / #{result.job_id}
            </Descriptions.Item>
            <Descriptions.Item label="报告 / 制品">
              报告 #{result.report_id} · 制品 #{result.log_artifact_id}
            </Descriptions.Item>
          </Descriptions>
          <Tabs
            size="small"
            items={[
              {
                key: 'stdout',
                label: `标准输出 (${result.stdout ? result.stdout.split('\n').length : 0} 行)`,
                children: (
                  <pre
                    style={{
                      margin: 0,
                      maxHeight: 200,
                      overflow: 'auto',
                      padding: 10,
                      borderRadius: 6,
                      background: 'var(--atp-subtle)',
                      fontSize: 12,
                    }}
                  >
                    {result.stdout || '（无标准输出）'}
                  </pre>
                ),
              },
              {
                key: 'stderr',
                label: `错误输出 (${result.stderr ? result.stderr.split('\n').length : 0} 行)`,
                children: (
                  <pre
                    style={{
                      margin: 0,
                      maxHeight: 200,
                      overflow: 'auto',
                      padding: 10,
                      borderRadius: 6,
                      background: 'var(--atp-subtle)',
                      color: result.stderr ? 'var(--atp-danger)' : undefined,
                      fontSize: 12,
                    }}
                  >
                    {result.stderr || '（无错误输出）'}
                  </pre>
                ),
              },
            ]}
          />
        </Space>
      )}
    </Card>
  );
}
