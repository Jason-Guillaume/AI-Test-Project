/**
 * 业务场景编排页面：左侧场景列表 + 右侧 React Flow 流程编排器 + 一键执行与结果回显。
 */
import { PlayCircleOutlined, PlusOutlined, SaveOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Input, List, Modal, Space, Tag, Typography } from 'antd';
import { useState } from 'react';
import { apiTestingApi } from '@/domains/api-testing/api/apiTestingApi';
import { scenariosApi } from '@/domains/scenarios/api/scenariosApi';
import { ScenarioFlowCanvas } from '@/domains/scenarios/components/ScenarioFlowCanvas';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { BusinessScenarioOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { EmptyState, ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { safeJsonStringify } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

const emptySteps: Array<Record<string, unknown>> = [];

function validSteps(steps: Array<Record<string, unknown>>) {
  if (!steps.length) return false;
  const ready = new Set<string>();
  for (const step of steps) {
    const dependencies = Array.isArray(step.depends_on) ? step.depends_on : step.depends_on ? [step.depends_on] : [];
    if (dependencies.some((id) => !ready.has(String(id)))) return false;
    if ((step.type ?? 'api') === 'api' && !step.api_definition_id) return false;
    if (step.type === 'assert' && !step.assertion && !step.rule) return false;
    ready.add(String(step.id));
  }
  return true;
}

export function ScenariosPage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();

  const [activeScenario, setActiveScenario] = useState<BusinessScenarioOut | null>(null);
  const [draftSteps, setDraftSteps] = useState<Array<Record<string, unknown>>>([]);
  const [createOpen, setCreateOpen] = useState(false);
  const [newName, setNewName] = useState('');
  const [newDesc, setNewDesc] = useState('');
  const [lastExecResult, setLastExecResult] = useState<Record<string, unknown> | null>(null);

  const listQuery = useQuery({
    queryKey: queryKeys.scenarios.list(projectId ?? 0),
    queryFn: () => scenariosApi.list(projectId!),
    enabled: Boolean(projectId),
  });

  const apiDefinitions = useQuery({
    queryKey: queryKeys.apiTesting.apis(projectId ?? 0, { page_size: 100 }),
    queryFn: () => apiTestingApi.listApis(projectId!, { page_size: 100 }),
    enabled: Boolean(projectId),
  });

  const createMutation = useMutation({
    mutationFn: () =>
      scenariosApi.create(projectId!, {
        name: newName.trim(),
        description: newDesc.trim(),
        preconditions: current?.preconditions ?? '',
        input_params: current?.input_params,
        setup_steps: current?.setup_steps,
        teardown_steps: current?.teardown_steps,
        assertions: current?.assertions,
        tags: current?.tags,
        steps: draftSteps,
        stop_on_failure: current?.stop_on_failure ?? true,
      }),
    onSuccess: (created) => {
      message.success('业务场景已保存');
      setCreateOpen(false);
      setNewName('');
      setNewDesc('');
      setActiveScenario(created);
      void queryClient.invalidateQueries({ queryKey: queryKeys.scenarios.list(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const executeMutation = useMutation({
    mutationFn: (scenarioId: number) => scenariosApi.execute(projectId!, scenarioId),
    onSuccess: (res) => {
      setLastExecResult(res);
      message.success('业务场景执行完成');
    },
    onError: (e) => message.error(getErrorMessage(e, '执行失败')),
  });

  if (!projectId) return <ProjectRequiredState />;
  if (listQuery.isPending) return <LoadingState tip="正在加载业务场景..." />;
  if (listQuery.isError) return <ErrorState error={listQuery.error} onRetry={listQuery.refetch} />;

  const scenarios = listQuery.data;
  const current = activeScenario ?? scenarios[0] ?? null;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="业务场景编排"
        subtitle="基于 React Flow 的跨接口多步骤业务流编排，支持依赖检查、参数映射、条件分支与一键执行"
        extra={
          <Space>
            <Button icon={<PlusOutlined />} onClick={() => setCreateOpen(true)}>
              新建场景
            </Button>
            {current ? (
              <Button
                type="primary"
                icon={<PlayCircleOutlined />}
                loading={executeMutation.isPending}
                onClick={() => executeMutation.mutate(current.id)}
              >
                执行当前场景
              </Button>
            ) : null}
          </Space>
        }
      />

      <div className="atp-split-pane" style={{ gridTemplateColumns: '260px 1fr' }}>
        <Card size="small" title={`场景列表 (${scenarios.length})`}>
          {scenarios.length === 0 ? (
            <EmptyState description="暂无业务场景，点击右上角新建" />
          ) : (
            <List
              size="small"
              dataSource={scenarios}
              renderItem={(item) => (
                <List.Item
                  onClick={() => {
                    setActiveScenario(item);
                    setLastExecResult(null);
                  }}
                  style={{
                    cursor: 'pointer',
                    padding: '8px 10px',
                    borderRadius: 6,
                    background: current?.id === item.id ? 'var(--atp-brandSoft)' : 'transparent',
                  }}
                >
                  <Space direction="vertical" size={2} style={{ width: '100%' }}>
                    <Space style={{ justifyContent: 'space-between', width: '100%' }}>
                      <Typography.Text strong>{item.name}</Typography.Text>
                      <Tag>v{item.version}</Tag>
                    </Space>
                    <Typography.Text type="secondary" ellipsis style={{ fontSize: 12 }}>
                      {item.description || '无描述'} · {item.steps.length} 步骤
                    </Typography.Text>
                  </Space>
                </List.Item>
              )}
            />
          )}
        </Card>

        <Card
          size="small"
          title={current ? `流程画布 · ${current.name}` : '流程编排画布'}
          extra={
            <Button
              size="small"
              icon={<SaveOutlined />}
              onClick={() => {
                setNewName(current ? `${current.name}-副本` : '新业务场景');
                setCreateOpen(true);
              }}
            >
              另存为新场景
            </Button>
          }
        >
          <ScenarioFlowCanvas
            initialSteps={current?.steps ?? emptySteps}
            apis={apiDefinitions.data?.items ?? []}
            onStepsChange={setDraftSteps}
          />
          {lastExecResult ? (
            <div style={{ marginTop: 12, padding: 10, background: 'var(--atp-subtle)', borderRadius: 6, border: '1px solid var(--atp-border)' }}>
              <Typography.Text strong style={{ fontSize: 12 }}>
                最近一次执行结果：
              </Typography.Text>
              <pre style={{ margin: '6px 0 0', fontSize: 12, maxHeight: 160, overflow: 'auto' }}>
                {safeJsonStringify(lastExecResult)}
              </pre>
            </div>
          ) : null}
        </Card>
      </div>

      <Modal
        title="保存业务场景"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={() => {
          if (!validSteps(draftSteps)) {
            message.warning('请检查节点配置与依赖，依赖步骤须在当前节点之前');
            return;
          }
          if (!newName.trim()) {
            message.warning('请输入场景名称');
            return;
          }
          createMutation.mutate();
        }}
        confirmLoading={createMutation.isPending}
      >
        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          <Input placeholder="场景名称（如：下单支付闭环）" value={newName} onChange={(e) => setNewName(e.target.value)} />
          <Input.TextArea
            rows={3}
            placeholder="场景业务描述"
            value={newDesc}
            onChange={(e) => setNewDesc(e.target.value)}
          />
        </Space>
      </Modal>
    </div>
  );
}
