/**
 * 业务场景编排页面：支持原地版本保存（乐观锁防覆盖）、另存为新场景、删除、版本历史、撤销/重做、DAG 拓扑校验与按环境执行。
 */
import { CopyOutlined, DeleteOutlined, HistoryOutlined, PlayCircleOutlined, PlusOutlined, SaveOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Drawer, Input, List, Modal, Popconfirm, Select, Space, Tag, Typography } from 'antd';
import { useState } from 'react';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { scenariosApi } from '@/domains/scenarios/api/scenariosApi';
import { ScenarioFlowCanvas } from '@/domains/scenarios/components/ScenarioFlowCanvas';
import { validateDagSteps } from '@/domains/scenarios/lib/scenarioDag';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { BusinessScenarioOut } from '@/shared/api/types';
import { PageHeader } from '@/shared/components/PageHeader';
import { EmptyState, ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { formatDateTime, safeJsonStringify } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

const emptySteps: Array<Record<string, unknown>> = [];

export function ScenariosPage() {
  const { message, modal } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();

  const [activeId, setActiveId] = useState<number | null>(null);
  const [draftSteps, setDraftSteps] = useState<Array<Record<string, unknown>>>([]);
  const [isDirty, setIsDirty] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [newName, setNewName] = useState('');
  const [newDesc, setNewDesc] = useState('');
  const [envId, setEnvId] = useState<number | undefined>(undefined);
  const [revisionsOpen, setRevisionsOpen] = useState(false);
  const [lastExecResult, setLastExecResult] = useState<Record<string, unknown> | null>(null);

  const listQuery = useQuery({
    queryKey: queryKeys.scenarios.list(projectId ?? 0),
    queryFn: () => scenariosApi.list(projectId!),
    enabled: Boolean(projectId),
  });
  const envsQuery = useQuery({
    queryKey: queryKeys.projects.environments(projectId ?? 0),
    queryFn: () => projectsApi.listEnvironments(projectId!),
    enabled: Boolean(projectId),
  });

  const scenarios = listQuery.data ?? [];
  const current: BusinessScenarioOut | null = scenarios.find((s) => s.id === activeId) ?? scenarios[0] ?? null;

  const revisionsQuery = useQuery({
    queryKey: ['project', projectId ?? 0, 'scenario-revisions', current?.id ?? 0],
    queryFn: () => scenariosApi.listRevisions(projectId!, current!.id),
    enabled: Boolean(projectId && current && revisionsOpen),
  });

  const saveCurrentMutation = useMutation({
    mutationFn: () =>
      scenariosApi.update(projectId!, current!.id, {
        steps: draftSteps,
        expected_version: current!.version,
        change_note: '画布原地保存',
      }),
    onSuccess: (updated) => {
      message.success(`业务场景已保存至 v${updated.version}`);
      setActiveId(updated.id);
      setIsDirty(false);
      void queryClient.invalidateQueries({ queryKey: queryKeys.scenarios.list(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e, '保存失败，可能存在版本冲突，请刷新后重试')),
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
      message.success(`业务场景「${created.name}」已保存`);
      setCreateOpen(false);
      setNewName('');
      setNewDesc('');
      setActiveId(created.id);
      setIsDirty(false);
      void queryClient.invalidateQueries({ queryKey: queryKeys.scenarios.list(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const deleteMutation = useMutation({
    mutationFn: (id: number) => scenariosApi.remove(projectId!, id),
    onSuccess: () => {
      message.success('业务场景已软删除至回收站');
      setActiveId(null);
      setIsDirty(false);
      void queryClient.invalidateQueries({ queryKey: queryKeys.scenarios.list(projectId!) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const executeMutation = useMutation({
    mutationFn: (scenarioId: number) => scenariosApi.execute(projectId!, scenarioId, envId),
    onSuccess: (res) => {
      setLastExecResult(res);
      message.success(`已执行已保存版本 v${current?.version ?? 1}`);
    },
    onError: (e) => message.error(getErrorMessage(e, '执行失败')),
  });

  const handleSelectScenario = (item: BusinessScenarioOut) => {
    if (item.id === current?.id) return;
    if (isDirty) {
      modal.confirm({
        title: '当前场景有未保存的画布变更',
        content: '切换场景将丢失未保存的修改，是否继续？',
        onOk: () => { setActiveId(item.id); setLastExecResult(null); setIsDirty(false); },
      });
      return;
    }
    setActiveId(item.id);
    setLastExecResult(null);
  };

  const handleSaveCurrent = () => {
    if (!current) return;
    const err = validateDagSteps(draftSteps);
    if (err) { message.warning(err); return; }
    saveCurrentMutation.mutate();
  };

  if (!projectId) return <ProjectRequiredState />;
  if (listQuery.isPending) return <LoadingState tip="正在加载业务场景..." />;
  if (listQuery.isError) return <ErrorState error={listQuery.error} onRetry={listQuery.refetch} />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="业务场景编排"
        subtitle="支持原地版本保存、另存为副本、撤销/重做、DAG 拓扑校验、远程接口选择与按环境执行已保存版本"
        extra={
          <Space wrap>
            <Select
              allowClear
              placeholder="选择执行环境"
              style={{ width: 165 }}
              value={envId}
              onChange={setEnvId}
              options={(envsQuery.data ?? []).map((e) => ({ value: e.id, label: e.name }))}
            />
            <Button icon={<PlusOutlined />} onClick={() => { setNewName(''); setNewDesc(''); setCreateOpen(true); }}>
              新建场景
            </Button>
            {current && (
              <Button
                type="primary"
                icon={<PlayCircleOutlined />}
                loading={executeMutation.isPending}
                onClick={() => {
                  if (isDirty) {
                    message.info(`当前画布有未保存草稿，将按已保存版本 v${current.version} 执行`);
                  }
                  executeMutation.mutate(current.id);
                }}
              >
                执行 v{current.version}
              </Button>
            )}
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
                  onClick={() => handleSelectScenario(item)}
                  style={{
                    cursor: 'pointer',
                    padding: '8px 10px',
                    borderRadius: 6,
                    background: current?.id === item.id ? 'var(--atp-brandSoft)' : 'transparent',
                  }}
                >
                  <Space direction="vertical" size={2} style={{ width: '100%' }}>
                    <Space style={{ justifyContent: 'space-between', width: '100%' }}>
                      <Typography.Text strong ellipsis style={{ maxWidth: 150 }}>{item.name}</Typography.Text>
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
          title={
            <Space>
              <span>{current ? `流程画布 · ${current.name}` : '流程编排画布'}</span>
              {current && <Tag>v{current.version}</Tag>}
              {isDirty && <Tag color="orange">未保存修改</Tag>}
            </Space>
          }
          extra={
            <Space wrap size={6}>
              {current && (
                <>
                  <Button size="small" type="primary" icon={<SaveOutlined />} loading={saveCurrentMutation.isPending} onClick={handleSaveCurrent}>
                    保存当前场景
                  </Button>
                  <Button size="small" icon={<HistoryOutlined />} onClick={() => setRevisionsOpen(true)}>版本历史</Button>
                  <Popconfirm title={`确认删除场景「${current.name}」？`} onConfirm={() => deleteMutation.mutate(current.id)}>
                    <Button size="small" danger icon={<DeleteOutlined />} loading={deleteMutation.isPending}>删除</Button>
                  </Popconfirm>
                </>
              )}
              <Button
                size="small"
                icon={<CopyOutlined />}
                onClick={() => { setNewName(current ? `${current.name}-副本` : '新业务场景'); setNewDesc(current?.description ?? ''); setCreateOpen(true); }}
              >
                另存为新场景
              </Button>
            </Space>
          }
        >
          <ScenarioFlowCanvas
            projectId={projectId}
            initialSteps={current?.steps ?? emptySteps}
            onStepsChange={setDraftSteps}
            onDirtyChange={setIsDirty}
          />
          {lastExecResult && (
            <div style={{ marginTop: 12, padding: 10, background: 'var(--atp-subtle)', borderRadius: 6, border: '1px solid var(--atp-border)' }}>
              <Typography.Text strong style={{ fontSize: 12 }}>最近一次执行结果：</Typography.Text>
              <pre style={{ margin: '6px 0 0', fontSize: 12, maxHeight: 160, overflow: 'auto' }}>{safeJsonStringify(lastExecResult)}</pre>
            </div>
          )}
        </Card>
      </div>

      <Modal
        title="新建 / 另存为业务场景"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        destroyOnHidden
        onOk={() => {
          const err = validateDagSteps(draftSteps);
          if (err) { message.warning(err); return; }
          if (!newName.trim()) { message.warning('请输入场景名称'); return; }
          createMutation.mutate();
        }}
        confirmLoading={createMutation.isPending}
      >
        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          <Input placeholder="场景名称（如：下单支付闭环）" value={newName} onChange={(e) => setNewName(e.target.value)} />
          <Input.TextArea rows={3} placeholder="场景业务描述" value={newDesc} onChange={(e) => setNewDesc(e.target.value)} />
        </Space>
      </Modal>

      <Drawer title={`版本历史 · ${current?.name ?? ''}`} open={revisionsOpen} onClose={() => setRevisionsOpen(false)} width={520} destroyOnHidden>
        <List
          size="small"
          loading={revisionsQuery.isFetching}
          dataSource={revisionsQuery.data ?? []}
          renderItem={(rev) => (
            <List.Item>
              <List.Item.Meta
                title={<Space><Tag color="blue">v{rev.version}</Tag><span>{rev.change_note || '版本更新'}</span></Space>}
                description={formatDateTime(rev.created_at)}
              />
            </List.Item>
          )}
        />
      </Drawer>
    </div>
  );
}
