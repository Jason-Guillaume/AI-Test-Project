/**
 * 自动化项目页面：绑定代码仓库、默认分支、流水线平台连接与远端任务（如 Jenkins Job）。
 *
 * - 支持绑定项目级云效 Codeup 代码仓库，实时拉取真实分支列表选择默认分支，兼容存量手填仓库地址的项目。
 * - 支持明确配置所选仓库、分支与提交 SHA 传递给 Jenkins Job 的参数名，并提示 Job 参数化构建配置。
 * - 已归档的旧云效 Flow / Dagu 项目标记为「待重新绑定」，保留原平台名称和历史记录。
 */
import {
  Alert,
  App,
  Button,
  Checkbox,
  Collapse,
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
import { Link, useSearchParams } from 'react-router-dom';
import { automationApi } from '@/features/automation/api/automation';
import type { AutomationProject, CheckoutParamConfig } from '@/features/automation/contracts';
import { useConsoleScope } from '@/app/providers/ConsoleScopeProvider';
import { getErrorMessage } from '@/shared/api/client';
import { PageContainer } from '@/shared/ui/PageState';
import { ResourceTable } from '@/shared/ui/ResourceTable';
import { sequenceColumn } from '@/shared/lib/sequence';
import { ProjectRequired, StatusTag, providerLabel } from '@/pages/console/AutomationCenter/shared';
import { AutomationRunDialog } from './Runs';

interface ProjectForm {
  integration_config_id?: number;
  code_repository_id?: number | null;
  name: string;
  repository_url?: string;
  repository_id?: string;
  pipeline_id?: string;
  pipeline_name?: string;
  default_branch?: string;
  default_environment?: string;
  pytest_args?: string;
  test_tags?: string;
  test_scope?: string;
  timeout_seconds?: number;
  notify_condition?: 'ALWAYS' | 'ONLY_FAILED' | 'NEVER';
  notification_channel_id?: number | null;
  checkout_branch_param?: string;
  checkout_commit_param?: string;
  checkout_repo_url_param?: string;
  checkout_run_id_param?: string;
  checkout_pass_commit_sha?: boolean;
  checkout_pass_repo_url?: boolean;
}

const DEFAULT_CHECKOUT_CFG: CheckoutParamConfig = {
  branch_param: 'BRANCH',
  commit_param: 'GIT_COMMIT',
  repo_url_param: 'REPO_URL',
  run_id_param: 'PLATFORM_EXECUTION_ID',
  pass_commit_sha: true,
  pass_repo_url: true,
};

/** 管理自动化项目、代码仓库绑定、流水线连接与默认执行参数。 */
export function ConsoleAutomationProjectsPage() {
  const { message, modal } = App.useApp();
  const queryClient = useQueryClient();
  const { currentProjectId } = useConsoleScope();
  const [params, setParams] = useSearchParams();
  const [open, setOpen] = useState(false);
  const [formKey, setFormKey] = useState(0);
  const [editing, setEditing] = useState<AutomationProject | null>(null);
  const [form] = Form.useForm<ProjectForm>();
  const [selectedConfigId, setSelectedConfigId] = useState<number | undefined>();
  const [selectedRepoId, setSelectedRepoId] = useState<number | undefined>();
  const linkedProjectId = Number(params.get('projectId'));
  const projectId = Number.isSafeInteger(linkedProjectId) && linkedProjectId > 0 ? linkedProjectId : currentProjectId;
  const requestedAutomationId = Number(params.get('automationProjectId') ?? params.get('automation_project_id'));
  const requiresPipeline = editing != null && editing.binding_status !== 'LOCAL_ONLY';
  const integrationLink = `/console/project-integrations?projectId=${projectId}`;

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
  const repositories = useQuery({
    queryKey: ['automation-code-repositories', projectId],
    queryFn: () => automationApi.listRepositories(projectId!),
    enabled: projectId != null && open,
  });

  const activeMcpConnections = (integrations.data?.items || []).filter(
    (item) => item.provider_type === 'MCP' && item.enabled,
  );
  const activeRepos = (repositories.data?.items || []).filter((item) => item.enabled);
  const selectedIntegration = activeMcpConnections.find((item) => item.id === selectedConfigId);
  const selectedRepo = activeRepos.find((item) => item.id === selectedRepoId);

  const remoteJobs = useQuery({
    queryKey: ['automation-mcp-jobs', selectedConfigId],
    queryFn: () => automationApi.listJobs(selectedConfigId!),
    enabled: open && selectedConfigId != null && selectedIntegration != null,
    retry: false,
  });

  const remoteBranches = useQuery({
    queryKey: ['automation-code-repository-branches', selectedRepoId, 'project-bind'],
    queryFn: () => automationApi.listBranches(selectedRepoId!, { page: 1, per_page: 100, fetch_all: true }),
    enabled: open && selectedRepoId != null && selectedRepo != null,
    retry: false,
  });

  const watchedPipelineId = Form.useWatch('pipeline_id', form);
  const watchedBranchParam = Form.useWatch('checkout_branch_param', form) ?? 'BRANCH';
  const watchedCommitParam = Form.useWatch('checkout_commit_param', form) ?? 'GIT_COMMIT';
  const watchedPassCommit = Form.useWatch('checkout_pass_commit_sha', form) ?? true;

  const matchedJob = (remoteJobs.data?.items || []).find(
    (job) => job.full_name === watchedPipelineId || job.name === watchedPipelineId,
  );
  // 若远端明确返回了该 Job 的参数定义，检查是否能接收所选分支或提交参数。
  const jobMissingCheckoutParams = (() => {
    if (!matchedJob || matchedJob.parameterized == null) return false;
    const declared = matchedJob.parameters || [];
    const expected = [watchedBranchParam, watchedPassCommit ? watchedCommitParam : ''].filter(Boolean);
    return expected.length > 0 && !expected.some((key) => declared.includes(key));
  })();

  const saveMutation = useMutation({
    mutationFn: (values: ProjectForm) => {
      const checkout_param_config: CheckoutParamConfig = {
        branch_param: (values.checkout_branch_param ?? 'BRANCH').trim(),
        commit_param: (values.checkout_commit_param ?? 'GIT_COMMIT').trim(),
        repo_url_param: (values.checkout_repo_url_param ?? 'REPO_URL').trim(),
        run_id_param: (values.checkout_run_id_param ?? 'PLATFORM_EXECUTION_ID').trim(),
        pass_commit_sha: values.checkout_pass_commit_sha ?? true,
        pass_repo_url: values.checkout_pass_repo_url ?? true,
      };
      const payload: Record<string, unknown> = {
        integration_config_id: values.integration_config_id,
        name: values.name,
        repository_url: values.repository_url || '',
        repository_id: values.repository_id || '',
        pipeline_id: values.integration_config_id ? values.pipeline_id : undefined,
        pipeline_name: values.pipeline_name || '',
        default_branch: values.default_branch || '',
        default_environment: values.default_environment || '',
        pytest_args: values.pytest_args || '',
        test_tags: values.test_tags || '',
        test_scope: values.test_scope || '',
        timeout_seconds: values.timeout_seconds,
        notify_condition: values.notify_condition,
        checkout_param_config,
      };
      if (values.notification_channel_id != null) {
        payload.notification_channel_id = values.notification_channel_id;
      }
      if (values.code_repository_id != null) {
        payload.code_repository_id = values.code_repository_id;
      } else if (editing && editing.code_repository_id != null) {
        payload.clear_code_repository = true;
      }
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
    setSelectedRepoId(undefined);
    setFormKey((k) => k + 1);
    setOpen(true);
    setTimeout(() => {
      form.setFieldsValue({
        default_branch: '',
        timeout_seconds: 3600,
        notify_condition: 'ALWAYS',
        checkout_branch_param: DEFAULT_CHECKOUT_CFG.branch_param,
        checkout_commit_param: DEFAULT_CHECKOUT_CFG.commit_param,
        checkout_repo_url_param: DEFAULT_CHECKOUT_CFG.repo_url_param,
        checkout_run_id_param: DEFAULT_CHECKOUT_CFG.run_id_param,
        checkout_pass_commit_sha: DEFAULT_CHECKOUT_CFG.pass_commit_sha,
        checkout_pass_repo_url: DEFAULT_CHECKOUT_CFG.pass_repo_url,
      });
    }, 0);
  };

  /** 打开编辑或重新绑定弹窗；待重新绑定项目不预选旧连接，要求明确选择新流水线连接和 Job。 */
  const openEdit = (row: AutomationProject) => {
    setEditing(row);
    const isRebind = row.binding_status === 'REBIND_REQUIRED';
    setSelectedConfigId(isRebind ? undefined : row.integration_config_id ?? undefined);
    setSelectedRepoId(row.code_repository_id ?? undefined);
    const cfg = row.checkout_param_config || DEFAULT_CHECKOUT_CFG;
    setFormKey((k) => k + 1);
    setOpen(true);
    setTimeout(() => {
      form.setFieldsValue({
        integration_config_id: isRebind ? undefined : row.integration_config_id ?? undefined,
        code_repository_id: row.code_repository_id ?? undefined,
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
        checkout_branch_param: cfg.branch_param,
        checkout_commit_param: cfg.commit_param,
        checkout_repo_url_param: cfg.repo_url_param,
        checkout_run_id_param: cfg.run_id_param,
        checkout_pass_commit_sha: cfg.pass_commit_sha,
        checkout_pass_repo_url: cfg.pass_repo_url,
      });
    }, 0);
  };

  const rebindCount = (listQuery.data?.items || []).filter(
    (item) => item.binding_status === 'REBIND_REQUIRED',
  ).length;
  const runProject = params.has('run') ? listQuery.data?.items.find((row) => row.id === requestedAutomationId) : undefined;

  const branchOptions = (remoteBranches.data?.items || []).map((branch) => ({
    value: branch.name,
    label: branch.default_branch
      ? `${branch.name}（默认 · ${branch.commit_short_sha}）`
      : `${branch.name}（${branch.commit_short_sha}）`,
  }));

  return (
    <PageContainer>
      <ProjectRequired projectId={projectId} />
      {rebindCount > 0 && (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 16 }}
          message={
            <span>
              当前有 {rebindCount} 个旧平台自动化项目处于「待重新绑定」状态。历史运行和报告已完整保留，请先在
              <Link to={`${integrationLink}&tab=pipelines`}>「项目设置 → 项目集成 → 流水线平台」</Link>
              添加连接后点击「重新绑定」。
            </span>
          }
        />
      )}
      <Space style={{ marginBottom: 16 }}>
        <Button type="primary" disabled={projectId == null} onClick={openCreate}>
          新建自动化项目
        </Button>
      </Space>
      {params.has('run') && !runProject && !listQuery.isFetching && (
        <Alert type="info" showIcon message="请选择自动化项目并点击该行的「运行」。" />
      )}
      {listQuery.isError && <Alert type="error" showIcon message={getErrorMessage(listQuery.error, '加载自动化项目失败')} />}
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
            title: '代码仓库',
            render: (_v, row: AutomationProject) =>
              row.code_repository_name ? (
                <Tag color="cyan">{row.code_repository_name}</Tag>
              ) : row.repository_url ? (
                <Typography.Text type="secondary" ellipsis style={{ maxWidth: 160 }}>
                  {row.repository_url}
                </Typography.Text>
              ) : (
                <Typography.Text type="secondary">未绑定</Typography.Text>
              ),
          },
          { title: '默认分支', dataIndex: 'default_branch', render: (value: string) => value || '-' },
          {
            title: '流水线平台',
            render: (_v, row: AutomationProject) =>
              row.binding_status === 'REBIND_REQUIRED' ? (
                <Space size={4}>
                  <Tag color="warning">待重新绑定</Tag>
                  {row.legacy_provider_type && <Tag>{providerLabel(row.legacy_provider_type)}</Tag>}
                </Space>
              ) : row.binding_status === 'LOCAL_ONLY' ? (
                <Tag>仅本地</Tag>
              ) : (
                <Tag color="blue">{row.integration_config_name || '流水线平台'}</Tag>
              ),
          },
          { title: '远端任务（Job）', dataIndex: 'pipeline_id', ellipsis: true },
          { title: '默认环境', dataIndex: 'default_environment', render: (v: string) => v || '-' },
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
                  <Button size="small" type="primary" disabled={!row.enabled}
                    onClick={() => setParams({ run: '1', ...(params.has('projectId') ? { projectId: String(projectId) } : {}), automationProjectId: String(row.id) })}>
                    运行
                  </Button>
                  <Button
                    size="small"
                    disabled={row.binding_status !== 'BOUND'}
                    onClick={() => verifyMutation.mutate(row.id)}
                  >
                    验证
                  </Button>
                  <Button
                    size="small"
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
              ? '重新绑定自动化项目到流水线平台'
              : '编辑自动化项目'
            : '新建自动化项目'
        }
        open={open}
        onCancel={() => setOpen(false)}
        onOk={() => form.submit()}
        confirmLoading={saveMutation.isPending}
        width={660}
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
            if (Object.prototype.hasOwnProperty.call(changed, 'code_repository_id')) {
              const repoId = changed.code_repository_id ?? undefined;
              setSelectedRepoId(repoId);
              const repo = activeRepos.find((item) => item.id === repoId);
              if (repo) {
                form.setFieldValue('repository_url', repo.repository_url);
                form.setFieldValue('repository_id', repo.repository_id);
                const resolvedDefault = repo.default_branch || repo.remote_default_branch || '';
                if (resolvedDefault) {
                  form.setFieldValue('default_branch', resolvedDefault);
                } else {
                  form.setFieldValue('default_branch', '');
                }
              }
            }
          }}
          onFinish={(values) => saveMutation.mutate(values)}
        >
          <Form.Item name="name" label="自动化项目名称" rules={[{ required: true, message: '请填写名称' }]}>
            <Input />
          </Form.Item>

          <Form.Item
            name="code_repository_id"
            label="代码仓库"
            extra={
              <span>
                流水线运行时可选择远端分支并追溯提交 SHA。可在
                <Link to={`${integrationLink}&tab=repositories`}>「项目设置 → 项目集成 → 代码仓库」</Link>
                添加通用 Git（HTTP 用户名/密码）或 Codeup 仓库。
              </span>
            }
          >
            <Select
              allowClear
              placeholder="选择项目下已绑定的代码仓库（可留空并手填仓库地址）"
              options={activeRepos.map((repo) => ({
                value: repo.id,
                label: `${repo.name}${repo.default_branch ? `（默认：${repo.default_branch}）` : '（未设默认分支）'}`,
              }))}
            />
          </Form.Item>

          {selectedRepoId != null ? (
            <Form.Item
              name="default_branch"
              label="默认分支（来自远端仓库分支）"
              rules={[{ required: true, message: '请从远端分支列表中选择默认分支' }]}
              extra={
                remoteBranches.isError
                  ? `拉取远端分支失败：${getErrorMessage(remoteBranches.error, '请检查仓库连通性')}。`
                  : '新绑定优先采用仓库默认分支，也可在此切换为该自动化项目的默认测试分支。'
              }
            >
              {branchOptions.length > 0 ? (
                <Select
                  showSearch
                  loading={remoteBranches.isFetching}
                  placeholder="请选择默认分支"
                  optionFilterProp="label"
                  options={branchOptions}
                />
              ) : (
                <Input placeholder="输入或等待远端分支加载" />
              )}
            </Form.Item>
          ) : (
            <>
              <Form.Item name="repository_url" label="代码仓库地址（未绑定 Codeup 时可手填）">
                <Input placeholder="https://codeup.aliyun.com/org/repo.git" />
              </Form.Item>
              <Form.Item name="default_branch" label="默认分支">
                <Input placeholder="例如：master 或 main" />
              </Form.Item>
            </>
          )}

          <Form.Item
            name="integration_config_id"
            label="流水线平台连接"
            rules={[{ required: requiresPipeline, message: '请选择项目下的流水线平台连接' }]}
            extra={
              <span>
                同一项目支持多个连接，执行时严格使用此处绑定的连接；可在
                <Link to={`${integrationLink}&tab=pipelines`}>「项目集成 → 流水线平台」</Link>
                维护。
              </span>
            }
          >
            <Select
              allowClear={!requiresPipeline}
              placeholder="可选，留空时仅运行本地脚本"
              options={activeMcpConnections.map((item) => ({
                value: item.id,
                label: `${item.name} · ${item.executable_ready ? '有权触发构建' : item.connection_status === 'connected' ? '仅可连接（缺权限/工具）' : '未检测'}`,
              }))}
              onChange={(id: number) => {
                form.setFieldValue('pipeline_id', '');
                form.setFieldValue('pipeline_name', '');
                queryClient.invalidateQueries({ queryKey: ['automation-mcp-jobs', id] });
              }}
            />
          </Form.Item>

          {selectedConfigId != null && (remoteJobs.data?.items || []).length > 0 && (
            <Form.Item label="从远端 Job 列表选择">
              <Select
                showSearch
                allowClear
                loading={remoteJobs.isFetching}
                placeholder="选择 Jenkins Job 自动填充全路径"
                optionFilterProp="label"
                options={(remoteJobs.data?.items || []).map((job) => ({
                  value: job.full_name,
                  label: job.parameters?.length
                    ? `${job.full_name}（参数：${job.parameters.join(', ')}）`
                    : job.parameterized === false
                      ? `${job.full_name}（未开启参数化构建）`
                      : job.description
                        ? `${job.full_name} · ${job.description}`
                        : job.full_name,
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

          {selectedConfigId != null && <>
          <Form.Item
            name="pipeline_id"
            label="远端任务 / Jenkins Job 全路径"
            rules={[{ required: true, message: '请填写远端 Job 全路径' }]}
          >
            <Input placeholder="例如：qa-folder/api-regression" />
          </Form.Item>

          {jobMissingCheckoutParams && (
            <Alert
              type="warning"
              showIcon
              style={{ marginBottom: 16 }}
              message="该 Jenkins Job 未声明与当前映射匹配的代码分支/提交参数"
              description={`远端声明的参数：${matchedJob?.parameters?.length ? matchedJob.parameters.join('、') : '无（非参数化 Job）'}。触发测试前若无法匹配，将被拦截以防跑错分支；请在 Jenkins Job 开启参数化构建并添加 ${watchedBranchParam || 'BRANCH'} 参数，或在下方「代码检出参数映射」对齐参数名。`}
            />
          )}

          <Form.Item name="pipeline_name" label="远端任务显示名称">
            <Input placeholder="可选，留空默认使用 Job 路径" />
          </Form.Item>

          <Collapse
            size="small"
            style={{ marginBottom: 16 }}
            items={[
              {
                key: 'checkout-params',
                label: '代码检出参数映射（如何将仓库/分支/提交传给 Jenkins Job）',
                children: (
                  <Space direction="vertical" style={{ width: '100%' }} size={8}>
                    <Typography.Text type="secondary">
                      触发构建时，平台会按以下参数名将所选分支、实时解析的提交 SHA、仓库地址和本次运行标识传给 Jenkins。请在 Jenkins Job 的源码管理中使用对应参数（如{' '}
                      <code>{'${BRANCH}'}</code> 或 <code>{'${GIT_COMMIT}'}</code>）。
                    </Typography.Text>
                    <Form.Item name="checkout_branch_param" label="分支参数名">
                      <Input placeholder="BRANCH" />
                    </Form.Item>
                    <Form.Item name="checkout_commit_param" label="提交 SHA 参数名">
                      <Input placeholder="GIT_COMMIT" />
                    </Form.Item>
                    <Form.Item name="checkout_pass_commit_sha" valuePropName="checked">
                      <Checkbox>触发时同步传递解析到的目标提交 SHA</Checkbox>
                    </Form.Item>
                    <Form.Item name="checkout_repo_url_param" label="仓库地址参数名">
                      <Input placeholder="REPO_URL" />
                    </Form.Item>
                    <Form.Item name="checkout_pass_repo_url" valuePropName="checked">
                      <Checkbox>触发时同步传递代码仓库地址</Checkbox>
                    </Form.Item>
                    <Form.Item name="checkout_run_id_param" label="并发运行关联标识参数名">
                      <Input placeholder="PLATFORM_EXECUTION_ID" />
                    </Form.Item>
                  </Space>
                ),
              },
            ]}
          />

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
          </>}
        </Form>
      </Modal>
      {runProject && <AutomationRunDialog key={runProject.id} project={runProject} onClose={() => {
        const next = new URLSearchParams(params);
        next.delete('run');
        next.delete('automationProjectId');
        next.delete('automation_project_id');
        setParams(next, { replace: true });
      }} />}
    </PageContainer>
  );
}
