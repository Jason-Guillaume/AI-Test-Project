// 自动化项目行的运行弹窗。复用远端触发接口，本地模式从开发后端读取可选脚本和当前 Git 版本。
import { Alert, App, AutoComplete, Button, Form, Input, Modal, Select, Space, Typography } from 'antd';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { automationApi } from '@/features/automation/api/automation';
import type { AutomationProject, LocalExecutionTrigger } from '@/features/automation/contracts';
import { projectsApi } from '@/features/projects/api/projects';
import { getErrorMessage } from '@/shared/api/client';
import { shortSha } from './shared';

type RemoteRun = {
  branch?: string;
  environment_name?: string;
  pytest_args?: string;
  test_tags?: string;
  test_scope?: string;
};

/** 在指定项目内手动选择本地脚本或已绑定的 Jenkins Job，提交后打开同一条执行记录。 */
export function AutomationRunDialog({ project, onClose }: { project: AutomationProject; onClose: () => void }) {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [mode, setMode] = useState<'local' | 'pipeline'>('local');
  const [profileName, setProfileName] = useState<string>();
  const [script, setScript] = useState<string>();
  const [environment, setEnvironment] = useState('');
  const [remoteForm] = Form.useForm<RemoteRun>();
  const attempt = useRef<{ payload: string; key: string } | null>(null);
  const submitting = useRef(false);
  const remoteAvailable = project.binding_status === 'BOUND' && project.provider_type === 'MCP';

  const profiles = useQuery({
    queryKey: ['automation-local-profiles', project.project_id],
    queryFn: () => automationApi.listLocalProfiles(project.project_id),
    enabled: mode === 'local', retry: false,
  });
  const profile = profiles.data?.find((item) => item.name === profileName);
  const version = useQuery({
    queryKey: ['automation-local-version', project.project_id, profileName],
    queryFn: () => automationApi.getLocalVersion(project.project_id, profileName!),
    enabled: mode === 'local' && profile != null, retry: false, refetchOnWindowFocus: false,
  });
  const branches = useQuery({
    queryKey: ['automation-repository-branches', project.project_id, project.code_repository_id],
    queryFn: () => automationApi.listBranches(project.code_repository_id!, { fetch_all: true }),
    enabled: mode === 'pipeline' && project.code_repository_id != null, retry: false,
  });
  const environments = useQuery({
    queryKey: ['project-environments', project.project_id],
    queryFn: () => projectsApi.listEnvironments(project.project_id),
    enabled: mode === 'pipeline', retry: false,
  });

  const trigger = useMutation({
    mutationFn: (submission: { mode: 'local'; body: Omit<LocalExecutionTrigger, 'idempotency_key'> } | { mode: 'pipeline'; body: RemoteRun }) => {
      const payload = JSON.stringify(submission);
      const key = attempt.current?.payload === payload ? attempt.current.key : crypto.randomUUID();
      attempt.current = { payload, key };
      return submission.mode === 'local'
        ? automationApi.triggerLocal(project.id, { ...submission.body, idempotency_key: key })
        : automationApi.trigger(project.id, { ...submission.body, idempotency_key: key });
    },
    onSuccess: (row) => {
      void queryClient.invalidateQueries({ queryKey: ['automation-executions', project.project_id] });
      void queryClient.invalidateQueries({ queryKey: ['automation-projects', project.project_id] });
      navigate(`/console/execution-records?tab=automation&projectId=${row.project_id}&runId=${row.id}`);
    },
    onError: (error) => message.error(getErrorMessage(error, '提交结果未知，请先检查执行记录，或使用相同选项重新提交')),
    onSettled: () => { submitting.current = false; },
  });

  /** 保留同一输入的幂等键，网络失败后重新提交也只运行一次。 */
  const submit = (submission: Parameters<typeof trigger.mutate>[0]) => {
    if (submitting.current) return;
    submitting.current = true;
    trigger.mutate(submission);
  };

  return <Modal
    title={`运行 · ${project.name}`}
    open
    width={640}
    onCancel={onClose}
    closable={!trigger.isPending}
    keyboard={!trigger.isPending}
    maskClosable={false}
    cancelButtonProps={{ disabled: trigger.isPending }}
    confirmLoading={trigger.isPending}
    okText="运行"
    cancelText="取消"
    okButtonProps={{ disabled: !project.enabled || (mode === 'local' && (!profile || !script || !version.data || version.isFetching || version.isError))
      || (mode === 'pipeline' && !remoteAvailable) }}
    onOk={() => {
      if (mode === 'pipeline') remoteForm.submit();
      else if (profile && script && version.data) submit({ mode, body: {
        profile: profile.name, script, environment_name: environment, branch: version.data.branch, commit_sha: version.data.commit_sha,
      } });
    }}
  >
    <Form layout="vertical" disabled={trigger.isPending}>
      <Form.Item label="执行方式">
        <Select value={mode} onChange={setMode} options={[
          { value: 'local', label: '本地脚本' },
          { value: 'pipeline', label: '流水线（Jenkins）', disabled: !remoteAvailable },
        ]} />
      </Form.Item>
      {mode === 'local' && <>
        {!profiles.isPending && (profiles.isError || profiles.data?.length === 0) && <Alert
          showIcon
          type={profiles.isError ? 'error' : 'info'}
          message={profiles.isError ? getErrorMessage(profiles.error, '读取本机配置失败') : '当前后端没有分配给该账号和项目的本机执行配置'}
          description="从运行在脚本所在电脑的开发控制台访问，并配置 AUTOMATION_LOCAL_PROFILES_FILE。"
        />}
        <Form.Item label="本机执行配置">
          <Select aria-label="本机执行配置" value={profileName} loading={profiles.isFetching} options={profiles.data?.map(({ name }) => ({ value: name }))}
            onChange={(name) => { setProfileName(name); setScript(undefined); setEnvironment(''); }} />
        </Form.Item>
        {profile && <>
          <Form.Item label="代码版本" extra="使用当前检出的工作区，记录执行前的脚本摘要与未提交改动。">
            <Space wrap>
              {version.data && <Typography.Text code>{version.data.branch || '分离 HEAD'} · {shortSha(version.data.commit_sha)} · {version.data.worktree_dirty ? '有未提交改动' : '工作区干净'}</Typography.Text>}
              <Button size="small" loading={version.isFetching} onClick={() => void version.refetch()}>读取当前版本</Button>
            </Space>
            {version.isError && <Alert type="error" message={getErrorMessage(version.error, '读取本机版本失败')} />}
          </Form.Item>
          <Form.Item label="测试脚本">
            <Select aria-label="测试脚本" showSearch value={script} onChange={setScript} options={profile.scripts.map((value) => ({ value }))} />
          </Form.Item>
          <Form.Item label="测试环境">
            <Select aria-label="测试环境" value={environment} onChange={setEnvironment}
              options={[{ value: '', label: '脚本默认环境' }, ...profile.environments.map((value) => ({ value }))]} />
          </Form.Item>
        </>}
      </>}
    </Form>
    {mode === 'pipeline' && <Form<RemoteRun> form={remoteForm} layout="vertical" disabled={trigger.isPending}
      initialValues={{ branch: project.default_branch, environment_name: project.default_environment }}
      onFinish={(body) => submit({ mode, body })}>
      <Form.Item label="流水线配置">
        <Typography.Text>{project.integration_config_name} · {project.pipeline_id}</Typography.Text>
      </Form.Item>
      <Form.Item name="branch" label="代码分支" rules={[{ required: true, message: '请选择代码分支' }]}>
        {project.code_repository_id == null
          ? <Input />
          : <Select showSearch loading={branches.isFetching} options={branches.data?.items.map((branch) => ({
            value: branch.name, label: `${branch.name} · ${shortSha(branch.commit_sha)}`,
          }))} />}
      </Form.Item>
      {branches.isError && <Alert type="warning" message={getErrorMessage(branches.error, '读取 Codeup 分支失败')}
        action={<Link to={`/console/project-integrations?projectId=${project.project_id}`}>项目集成</Link>} />}
      <Form.Item name="environment_name" label="测试环境">
        <AutoComplete options={environments.data?.items.map((item) => ({ value: item.name, label: item.display_name }))} />
      </Form.Item>
      <Form.Item name="pytest_args" label="pytest 参数"><Input placeholder={project.pytest_args} /></Form.Item>
      <Form.Item name="test_tags" label="测试标签"><Input placeholder={project.test_tags} /></Form.Item>
      <Form.Item name="test_scope" label="测试范围"><Input placeholder={project.test_scope} /></Form.Item>
    </Form>}
  </Modal>;
}
