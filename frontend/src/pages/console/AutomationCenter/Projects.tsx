/**
 * 自动化项目页面：明确绑定项目级流水线 MCP 连接与远端任务（如 Jenkins Job）。
 *
 * 已归档的旧云效 Flow / Dagu 项目标记为「待重新绑定」，保留原平台名称和历史记录，
 * 必须由用户显式重新绑定到有效的 MCP 连接和远端任务后方可再次执行。
 */
import {
  Alert,
  App,
  Button,
  Form,
  Input,
  InputNumber,
  Modal,
  Select,
  Space,
  Tag,
  Typography,
} from 'antd';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { automationApi } from '@/features/automation/api/automation';
import type { AutomationProject } from '@/features/automation/contracts';
import { useConsoleScope } from '@/app/providers/ConsoleScopeProvider';
import { getErrorMessage } from '@/shared/api/client';
import { PageContainer } from '@/shared/ui/PageState';
import { ResourceTable } from '@/shared/ui/ResourceTable';
import { sequenceColumn } from '@/shared/lib/sequence';
import { ProjectRequired, StatusTag, providerLabel } from '@/pages/console/AutomationCenter/shared';

interface ProjectForm {
  integration_config_id: number;
  name: string;
  repository_url?: string;
  repository_id?: string;
  pipeline_id: string;
  pipeline_name?: string;
  default_branch?: string;
  default_environment?: string;
  pytest_args?: string;
  test_tags?: string;
  test_scope?: string;
  timeout_seconds?: number;
  notify_condition?: 'ALWAYS' | 'ONLY_FAILED' | 'NEVER';
  notification_channel_id?: number | null;
}

/** 管理自动化项目、MCP 连接绑定与默认执行参数。 */
export function ConsoleAutomationProjectsPage() {
  const { message, modal } = App.useApp();
  const queryClient = useQueryClient();
  const { currentProjectId } = useConsoleScope();
  const [open, setOpen] = useState(false);
  const [formKey, setFormKey] = useState(0);
  const [editing, setEditing] = useState<AutomationProject | null>(null);
  const [form] = Form.useForm<ProjectForm>();
  const [selectedConfigId, setSelectedConfigId] = useState<number | undefined>();
  const projectId = currentProjectId;

  const listQuery = useQuery({
    queryKey: ['automation-projects', projectId],
    queryFn: () => automationApi.listProjects(projectId!),
    enabled: projectId != null,
  });
  const integrations = useQuery({
    queryKey: ['automation-integrations', projectId],
    queryFn: () => automationApi.listIntegrations(projectId!),
    enabled: projectId != null && open,
  });

  const activeMcpConnections = (integrations.data?.items || []).filter(
    (item) => item.provider_type === 'MCP' && item.enabled,
  );
  const selectedIntegration = activeMcpConnections.find((item) => item.id === selectedConfigId);

  const remoteJobs = useQuery({
    queryKey: ['automation-mcp-jobs', selectedConfigId],
    queryFn: () => automationApi.listJobs(selectedConfigId!),
    enabled: open && selectedConfigId != null && selectedIntegration != null,
    retry: false,
  });

  const saveMutation = useMutation({
    mutationFn: (values: ProjectForm) => {
      const { notification_channel_id, ...rest } = values;
      const payload =
        notification_channel_id == null ? rest : { ...rest, notification_channel_id };
      return editing
        ? automationApi.updateProject(editing.id, payload)
        : automationApi.createProject(projectId!, payload);
    },
    onSuccess: () => {
      message.success(editing ? '自动化项目已更新' : '自动化项目已创建');
      setOpen(false);
      queryClient.invalidateQueries({ queryKey: ['automation-projects'] });
    },
    onError: (error) => message.error(getErrorMessage(error, '保存失败')),
  });

  const deleteMutation = useMutation({
    mutationFn: (id: number) => automationApi.deleteProject(id),
    onSuccess: () => {
      message.success('已移入回收站');
      queryClient.invalidateQueries({ queryKey: ['automation-projects'] });
    },
    onError: (error) => message.error(getErrorMessage(error, '删除失败')),
  });

  const verifyMutation = useMutation({
    mutationFn: (id: number) => automationApi.verifyProject(id),
    onSuccess: (result) => {
      if (result.ok && result.executable_ready) {
        message.success(result.message);
      } else {
        message.warning(result.message);
      }
    },
    onError: (error) => message.error(getErrorMessage(error, '验证失败')),
  });

  /** 初始化新建自动化项目表单。 */
  const openCreate = () => {
    setEditing(null);
    setSelectedConfigId(undefined);
    setFormKey((k) => k + 1);
    setOpen(true);
    setTimeout(() => {
      form.setFieldsValue({
        default_branch: 'master',
        timeout_seconds: 3600,
        notify_condition: 'ALWAYS',
      });
    }, 0);
  };

  /** 打开编辑或重新绑定弹窗；待重新绑定项目不预选旧连接，要求明确选择新 MCP 连接和 Job。 */
  const openEdit = (row: AutomationProject) => {
    setEditing(row);
    const isRebind = row.binding_status === 'REBIND_REQUIRED' || row.provider_type !== 'MCP';
    setSelectedConfigId(isRebind ? undefined : row.integration_config_id);
    setFormKey((k) => k + 1);
    setOpen(true);
    setTimeout(() => {
      form.setFieldsValue({
        integration_config_id: isRebind ? undefined : row.integration_config_id,
        name: row.name,
        repository_url: row.repository_url,
        repository_id: row.repository_id,
        pipeline_id: isRebind ? '' : row.pipeline_id,
        pipeline_name: isRebind ? '' : row.pipeline_name,
        default_branch: row.default_branch,
        default_environment: row.default_environment,
        pytest_args: row.pytest_args,
        test_tags: row.test_tags,
        test_scope: row.test_scope,
        timeout_seconds: row.timeout_seconds,
        notify_condition: row.notify_condition,
        notification_channel_id: row.notification_channel_id,
      });
    }, 0);
  };

  const rebindCount = (listQuery.data?.items || []).filter(
    (item) => item.binding_status === 'REBIND_REQUIRED',
  ).length;

  return (
    <PageContainer>
      <ProjectRequired projectId={projectId} />
      {rebindCount > 0 && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 16 }}
          message={`当前有 ${rebindCount} 个旧平台自动化项目处于「待重新绑定」状态。历史运行和报告已完整保留，请在「流水线 MCP 接入」配置连接后点击「重新绑定」。`}
        />
      )}
      <Space style={{ marginBottom: 16 }}>
        <Button type="primary" disabled={projectId == null} onClick={openCreate}>
          新建自动化项目
        </Button>
      </Space>
      <ResourceTable
        rowKey={(row) => row.id}
        loading={listQuery.isFetching}
        dataSource={listQuery.data?.items || []}
        total={listQuery.data?.total || 0}
        pagination={{ page: 1, page_size: 100 }}
        onPaginationChange={() => undefined}
        columns={[
          sequenceColumn<AutomationProject>({ page: 1, pageSize: 100 }),
          { title: '名称', dataIndex: 'name' },
          {
            title: '绑定状态',
            render: (_v, row: AutomationProject) =>
              row.binding_status === 'REBIND_REQUIRED' ? (
                <Space size={4}>
                  <Tag color="warning">待重新绑定</Tag>
                  {row.legacy_provider_type && (
                    <Tag>{providerLabel(row.legacy_provider_type)}</Tag>
                  )}
                </Space>
              ) : (
                <Tag color="blue">{row.integration_config_name || '流水线 MCP'}</Tag>
              ),
          },
          { title: '远端任务（Job）', dataIndex: 'pipeline_id', ellipsis: true },
          { title: '默认分支', dataIndex: 'default_branch' },
          { title: '默认环境', dataIndex: 'default_environment' },
          {
            title: '最近状态',
            dataIndex: 'last_status',
            render: (status: string | null) => <StatusTag status={status} />,
          },
          {
            title: '最近执行',
            dataIndex: 'last_execution_at',
            render: (value: string | null) => (value ? new Date(value).toLocaleString() : '-'),
          },
          {
            title: '操作',
            render: (_v, row: AutomationProject) => {
              const needsRebind = row.binding_status === 'REBIND_REQUIRED';
              return (
                <Space>
                  <Button
                    size="small"
                    disabled={needsRebind}
                    onClick={() => verifyMutation.mutate(row.id)}
                  >
                    验证
                  </Button>
                  <Button
                    size="small"
                    type={needsRebind ? 'primary' : 'default'}
                    onClick={() => openEdit(row)}
                  >
                    {needsRebind ? '重新绑定' : '编辑'}
                  </Button>
                  <Button
                    size="small"
                    danger
                    onClick={() =>
                      modal.confirm({
                        title: '将自动化项目移入回收站？',
                        content: '历史执行记录、报告文件和附件索引都会保留。',
                        onOk: () => deleteMutation.mutateAsync(row.id),
                      })
                    }
                  >
                    删除
                  </Button>
                </Space>
              );
            },
          },
        ]}
      />

      <Modal
        title={
          editing
            ? editing.binding_status === 'REBIND_REQUIRED'
              ? '重新绑定自动化项目到流水线 MCP'
              : '编辑自动化项目'
            : '新建自动化项目'
        }
        open={open}
        onCancel={() => setOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={saveMutation.isPending}
        width={600}
        destroyOnHidden
      >
        <Form<ProjectForm>
          key={formKey}
          form={form}
          layout="vertical"
          onValuesChange={(changed: Partial<ProjectForm>) => {
            if (Object.prototype.hasOwnProperty.call(changed, 'integration_config_id')) {
              setSelectedConfigId(changed.integration_config_id);
            }
          }}
          onFinish={(values) => saveMutation.mutate(values)}
        >
          <Form.Item
            name="integration_config_id"
            label="流水线 MCP 连接"
            rules={[{ required: true, message: '请选择项目下的流水线 MCP 连接' }]}
          >
            <Select
              placeholder="选择已启用的流水线 MCP 连接"
              options={activeMcpConnections.map((item) => ({
                value: item.id,
                label: `${item.name} · ${item.executable_ready ? '可执行' : item.connection_status === 'connected' ? '缺少工具' : '未检测'}`,
              }))}
              onChange={(id: number) => {
                form.setFieldValue('pipeline_id', '');
                form.setFieldValue('pipeline_name', '');
                queryClient.invalidateQueries({ queryKey: ['automation-mcp-jobs', id] });
              }}
            />
          </Form.Item>
          <Form.Item name="name" label="自动化项目名称" rules={[{ required: true, message: '请填写名称' }]}>
            <Input />
          </Form.Item>
          {selectedConfigId != null && (remoteJobs.data?.items || []).length > 0 && (
            <Form.Item label="从远端 Job 列表快速选择">
              <Select
                showSearch
                allowClear
                loading={remoteJobs.isFetching}
                placeholder="选择 Jenkins Job 自动填充全路径"
                optionFilterProp="label"
                options={(remoteJobs.data?.items || []).map((job) => ({
                  value: job.full_name,
                  label: job.description ? `${job.full_name} · ${job.description}` : job.full_name,
                }))}
                onChange={(value: string | undefined) => {
                  if (value) {
                    form.setFieldValue('pipeline_id', value);
                    form.setFieldValue('pipeline_name', value.split('/').pop() || value);
                  }
                }}
              />
            </Form.Item>
          )}
          {selectedConfigId != null && remoteJobs.isError && (
            <Typography.Paragraph type="warning">
              自动拉取远端 Job 列表失败：{getErrorMessage(remoteJobs.error, '请检查连接与权限')}，仍可手动填写 Job 全路径。
            </Typography.Paragraph>
          )}
          <Form.Item
            name="pipeline_id"
            label="远端任务 / Jenkins Job 全路径"
            rules={[{ required: true, message: '请填写远端 Job 全路径' }]}
          >
            <Input placeholder="例如：qa-folder/api-regression" />
          </Form.Item>
          <Form.Item name="pipeline_name" label="远端任务显示名称">
            <Input placeholder="可选，留空默认使用 Job 路径" />
          </Form.Item>
          <Form.Item name="repository_url" label="代码仓库地址（可选）">
            <Input placeholder="https://git.example.com/org/repo.git" />
          </Form.Item>
          <Form.Item name="default_branch" label="默认分支">
            <Input />
          </Form.Item>
          <Form.Item name="default_environment" label="默认测试环境">
            <Input />
          </Form.Item>
          <Form.Item name="pytest_args" label="pytest 参数">
            <Input placeholder="-q --maxfail=1" />
          </Form.Item>
          <Form.Item name="test_tags" label="测试标签">
            <Input placeholder="smoke" />
          </Form.Item>
          <Form.Item name="test_scope" label="测试范围">
            <Input placeholder="tests/login" />
          </Form.Item>
          <Form.Item name="timeout_seconds" label="超时（秒，最多 10800）">
            <InputNumber min={60} max={10800} style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="notify_condition" label="飞书通知">
            <Select
              options={[
                { value: 'ALWAYS', label: '每次完成都通知' },
                { value: 'ONLY_FAILED', label: '仅失败或超时通知' },
                { value: 'NEVER', label: '不通知' },
              ]}
            />
          </Form.Item>
        </Form>
      </Modal>
    </PageContainer>
  );
}
