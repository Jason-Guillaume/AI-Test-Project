/**
 * 手动触发参数化构建页面。
 *
 * 选择已绑定流水线 MCP 连接的自动化项目后提交构建，展示连接、Job 全路径、队列 ID、构建号、
 * 实时状态与控制台日志。遇到触发超时或缺少可追踪标识时明确展示「待核对」，不自动重试。
 */
import {
  Alert,
  App,
  Button,
  Card,
  Descriptions,
  Form,
  Input,
  Modal,
  Select,
  Space,
  Typography,
} from 'antd';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useRef, useState } from 'react';
import { automationApi } from '@/features/automation/api/automation';
import type { AutomationExecution } from '@/features/automation/contracts';
import { useConsoleScope } from '@/app/providers/ConsoleScopeProvider';
import { getErrorMessage } from '@/shared/api/client';
import { PageContainer } from '@/shared/ui/PageState';
import {
  ProjectRequired,
  ReportLink,
  StatusTag,
  providerLabel,
} from '@/pages/console/AutomationCenter/shared';

/** 手动触发流水线 MCP 构建并追踪至终态。 */
export function ConsoleAutomationRunsPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { currentProjectId } = useConsoleScope();
  const [form] = Form.useForm();
  const [current, setCurrent] = useState<AutomationExecution | null>(null);
  const [consoleOpen, setConsoleOpen] = useState(false);
  const submitting = useRef(false);

  const projects = useQuery({
    queryKey: ['automation-projects', currentProjectId],
    queryFn: () => automationApi.listProjects(currentProjectId!),
    enabled: currentProjectId != null,
  });

  const detail = useQuery({
    queryKey: ['automation-execution', current?.id],
    queryFn: () => automationApi.getExecution(current!.id),
    enabled: current != null,
    refetchInterval: (query) => {
      const row = query.state.data;
      if (!row || row.sync_stopped || row.status === 'UNVERIFIED') return false;
      return row.status === 'PENDING' || row.status === 'RUNNING' ? 3000 : false;
    },
  });

  const execution = detail.data || current;
  const selectedProjectId = Form.useWatch('automation_project_id', form);
  const selectedProject = projects.data?.items.find((item) => item.id === selectedProjectId);

  const consoleQuery = useQuery({
    queryKey: ['automation-console-log', execution?.id],
    queryFn: () => automationApi.consoleLog(execution!.id),
    enabled: consoleOpen && execution != null,
    retry: false,
    refetchInterval:
      execution && !execution.sync_stopped && (execution.status === 'PENDING' || execution.status === 'RUNNING')
        ? 5000
        : false,
  });

  const trigger = useMutation({
    mutationFn: (values: {
      automation_project_id: number;
      branch?: string;
      environment_name?: string;
      pytest_args?: string;
      test_tags?: string;
      test_scope?: string;
    }) => {
      const { automation_project_id, ...body } = values;
      return automationApi.trigger(automation_project_id, {
        ...body,
        idempotency_key: crypto.randomUUID(),
      });
    },
    onSuccess: (row) => {
      setCurrent(row);
      if (row.status === 'UNVERIFIED') {
        message.warning('触发结果待核对：远端超时或未返回可追踪标识，请到外部平台核对，切勿盲目重试');
      } else {
        const ref = row.external_build_number
          ? `构建 #${row.external_build_number}`
          : row.external_queue_id
            ? `队列 #${row.external_queue_id}`
            : row.pipeline_run_id || '已提交';
        message.success(`已提交至 ${row.integration_config_name || 'MCP'}（${ref}）`);
      }
      queryClient.invalidateQueries({ queryKey: ['automation-executions'] });
    },
    onError: (error) => message.error(getErrorMessage(error, '触发失败')),
  });

  const cancel = useMutation({
    mutationFn: (id: number) => automationApi.cancel(id),
    onSuccess: (row) => {
      setCurrent(row);
      message.success('已取消构建');
      queryClient.invalidateQueries({ queryKey: ['automation-executions'] });
    },
    onError: (error) => message.error(getErrorMessage(error, '取消失败')),
  });

  const sync = useMutation({
    mutationFn: (id: number) => automationApi.sync(id),
    onSuccess: (row) => {
      setCurrent(row);
      message.success('状态已同步');
      queryClient.invalidateQueries({ queryKey: ['automation-executions'] });
    },
    onError: (error) => message.error(getErrorMessage(error, '同步失败')),
  });

  const retry = useMutation({
    mutationFn: (row: AutomationExecution) =>
      automationApi.trigger(row.automation_project_id, {
        branch: row.branch,
        environment_name: row.environment_name,
        pytest_args: row.pytest_args,
        test_tags: row.test_tags,
        test_scope: row.test_scope,
        idempotency_key: crypto.randomUUID(),
      }),
    onSuccess: (row) => {
      setCurrent(row);
      message.success('已创建新的执行');
      queryClient.invalidateQueries({ queryKey: ['automation-executions'] });
    },
    onError: (error) => message.error(getErrorMessage(error, '重试失败')),
  });

  const selectedUnbound =
    selectedProject?.binding_status === 'REBIND_REQUIRED' ||
    (selectedProject != null && selectedProject.provider_type !== 'MCP');

  return (
    <PageContainer>
      <ProjectRequired projectId={currentProjectId} />
      <Card title="触发流水线构建">
        <Form
          className="form-reading-width"
          form={form}
          layout="vertical"
          onFinish={(values) => {
            if (submitting.current || trigger.isPending) return;
            submitting.current = true;
            trigger.mutate(values, {
              onSettled: () => {
                submitting.current = false;
              },
            });
          }}
        >
          <Form.Item
            name="automation_project_id"
            label="自动化项目"
            rules={[{ required: true, message: '请选择自动化项目' }]}
          >
            <Select
              aria-label="自动化项目"
              placeholder="选择已绑定 MCP 连接的自动化项目"
              options={(projects.data?.items || []).map((item) => {
                const disabled = item.binding_status === 'REBIND_REQUIRED' || item.provider_type !== 'MCP';
                return {
                  value: item.id,
                  disabled,
                  label: `${item.name} / ${item.pipeline_id}${disabled ? '（待重新绑定）' : ''}`,
                };
              })}
            />
          </Form.Item>
          {selectedProject && (
            <Typography.Paragraph type="secondary">
              连接：{selectedProject.integration_config_name || '-'} ｜ 远端任务：{selectedProject.pipeline_id}
            </Typography.Paragraph>
          )}
          <Form.Item name="branch" label="Git 分支">
            <Input
              placeholder={`留空使用默认分支${selectedProject ? `（${selectedProject.default_branch}）` : ''}`}
            />
          </Form.Item>
          <Form.Item name="environment_name" label="测试环境">
            <Input placeholder="留空使用默认环境" />
          </Form.Item>
          <Form.Item name="pytest_args" label="pytest 参数">
            <Input />
          </Form.Item>
          <Form.Item name="test_tags" label="测试标签">
            <Input />
          </Form.Item>
          <Form.Item name="test_scope" label="测试范围">
            <Input />
          </Form.Item>
          <Button
            type="primary"
            htmlType="submit"
            aria-label="执行自动化测试"
            loading={trigger.isPending}
            disabled={currentProjectId == null || selectedUnbound}
          >
            触发构建
          </Button>
        </Form>
      </Card>

      {execution && (
        <Card title="本次执行" style={{ marginTop: 16 }}>
          {execution.status === 'UNVERIFIED' && (
            <Alert
              type="warning"
              showIcon
              style={{ marginBottom: 16 }}
              message="本次执行状态为「待核对」"
              description={
                execution.error_message ||
                '触发请求超时或未返回可追踪的队列/构建标识。平台不会自动重试，请到 Jenkins 核实构建是否已启动。'
              }
            />
          )}
          <Descriptions column={2}>
            <Descriptions.Item label="平台执行 ID">{execution.id}</Descriptions.Item>
            <Descriptions.Item label="连接 / 平台">
              {execution.integration_config_name || providerLabel(execution.provider_type)}
            </Descriptions.Item>
            <Descriptions.Item label="远端任务">{execution.pipeline_id}</Descriptions.Item>
            <Descriptions.Item label="状态">
              <StatusTag status={execution.status} />
            </Descriptions.Item>
            <Descriptions.Item label="队列 ID">{execution.external_queue_id || '-'}</Descriptions.Item>
            <Descriptions.Item label="构建号">
              {execution.external_build_number ? `#${execution.external_build_number}` : '-'}
            </Descriptions.Item>
            <Descriptions.Item label="外部状态">{execution.external_status || '-'}</Descriptions.Item>
            <Descriptions.Item label="运行链接">
              {execution.external_run_url ? (
                <a href={execution.external_run_url} target="_blank" rel="noreferrer">
                  打开远端构建
                </a>
              ) : (
                '-'
              )}
            </Descriptions.Item>
            <Descriptions.Item label="分支">{execution.branch || '-'}</Descriptions.Item>
            <Descriptions.Item label="环境">{execution.environment_name || '-'}</Descriptions.Item>
            <Descriptions.Item label="通知">{execution.notify_status}</Descriptions.Item>
            <Descriptions.Item label="报告">
              <ReportLink reportId={execution.report_id} />
            </Descriptions.Item>
          </Descriptions>
          {execution.error_message && execution.status !== 'UNVERIFIED' && (
            <Typography.Paragraph type="danger">{execution.error_message}</Typography.Paragraph>
          )}
          <Space>
            <Button
              aria-label="取消执行"
              disabled={
                execution.provider_type !== 'MCP' ||
                execution.sync_stopped ||
                (execution.status !== 'PENDING' && execution.status !== 'RUNNING')
              }
              loading={cancel.isPending}
              onClick={() => cancel.mutate(execution.id)}
            >
              取消构建
            </Button>
            <Button
              disabled={
                execution.provider_type !== 'MCP' ||
                execution.sync_stopped ||
                (execution.status !== 'PENDING' && execution.status !== 'RUNNING')
              }
              loading={sync.isPending}
              onClick={() => sync.mutate(execution.id)}
            >
              手动同步状态
            </Button>
            <Button
              disabled={
                execution.provider_type !== 'MCP' ||
                !['FAILED', 'TIMEOUT', 'CANCELLED'].includes(execution.status)
              }
              loading={retry.isPending}
              onClick={() => retry.mutate(execution)}
            >
              重新触发
            </Button>
            <Button onClick={() => setConsoleOpen(true)}>构建日志</Button>
          </Space>
          {execution.log_excerpt && (
            <pre
              style={{
                marginTop: 16,
                maxHeight: 240,
                overflow: 'auto',
                background: '#f6f8fa',
                padding: 12,
              }}
            >
              {execution.log_excerpt}
            </pre>
          )}
        </Card>
      )}

      <Modal
        title="构建控制台日志"
        open={consoleOpen}
        onCancel={() => setConsoleOpen(false)}
        footer={null}
        width={900}
        destroyOnHidden
      >
        {consoleQuery.data?.truncated && (
          <Typography.Text type="secondary">仅显示最近 200 KB</Typography.Text>
        )}
        {consoleQuery.isError && (
          <Space>
            <Typography.Paragraph type="danger">
              {getErrorMessage(consoleQuery.error, '读取日志失败')}
            </Typography.Paragraph>
            <Button onClick={() => consoleQuery.refetch()}>重试</Button>
          </Space>
        )}
        <pre
          style={{
            maxHeight: '65vh',
            overflow: 'auto',
            background: '#101820',
            color: '#e6edf3',
            padding: 16,
            whiteSpace: 'pre-wrap',
          }}
        >
          {consoleQuery.isFetching ? '正在读取日志…' : consoleQuery.data?.content || '暂无日志'}
        </pre>
      </Modal>
    </PageContainer>
  );
}
