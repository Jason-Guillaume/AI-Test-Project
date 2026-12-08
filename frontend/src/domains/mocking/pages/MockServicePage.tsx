/**
 * Mock 服务管理页面：路由规则配置与优先级冲突告警、场景状态机、干跑试跑与服务端分页命中日志。
 */
import { CopyOutlined, DeleteOutlined, EditOutlined, PlayCircleOutlined, PlusOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Card, Descriptions, Popconfirm, Space, Switch, Tabs, Tag } from 'antd';
import { useMemo, useState } from 'react';
import { mockingApi } from '@/domains/mocking/api/mockingApi';
import { MockLogsTab } from '@/domains/mocking/components/MockLogsTab';
import { MockRuleDryRunDrawer } from '@/domains/mocking/components/MockRuleDryRunDrawer';
import { MockRuleModal, type MockRuleModalInitial } from '@/domains/mocking/components/MockRuleModal';
import { MockScenariosTab } from '@/domains/mocking/components/MockScenariosTab';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { MockRuleOut } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { PageHeader } from '@/shared/components/PageHeader';
import { SplitWorkspace } from '@/shared/components/SplitWorkspace';
import { EmptyState, ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { MethodTag } from '@/shared/components/StatusTag';
import { useRegisterPageContext } from '@/shared/context/PageContext';
import { safeJsonStringify } from '@/shared/lib/formatters';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function MockServicePage() {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const { projectId } = useWorkspace();
  const [selectedRule, setSelectedRule] = useState<number>();
  const [modalOpen, setModalOpen] = useState(false);
  const [editingRuleId, setEditingRuleId] = useState<number | null>(null);
  const [modalInitialRule, setModalInitialRule] = useState<MockRuleModalInitial | null>(null);
  const [modalScenarioName, setModalScenarioName] = useState<string | undefined>();
  const [dryRunOpen, setDryRunOpen] = useState(false);

  const rulesQuery = useQuery({
    queryKey: queryKeys.mocking.rules(projectId ?? 0),
    queryFn: () => mockingApi.listRules(projectId!),
    enabled: Boolean(projectId),
  });

  const precedenceQuery = useQuery({
    queryKey: [...queryKeys.mocking.rules(projectId ?? 0), 'precedence'] as const,
    queryFn: () => mockingApi.getRulePrecedence(projectId!),
    enabled: Boolean(projectId),
  });

  const invalidateMockQueries = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.mocking.rules(projectId!) });
    void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'mock-scenarios'] });
  };

  const deleteMutation = useMutation({
    mutationFn: (ruleId: number) => mockingApi.deleteRule(projectId!, ruleId),
    onSuccess: () => {
      message.success('Mock 规则已删除');
      setSelectedRule(undefined);
      invalidateMockQueries();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const toggleMutation = useMutation({
    mutationFn: ({ ruleId, enabled }: { ruleId: number; enabled: boolean }) =>
      mockingApi.toggleRule(projectId!, ruleId, enabled),
    onSuccess: () => {
      message.success('规则状态已切换');
      invalidateMockQueries();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const rules = useMemo(() => rulesQuery.data ?? [], [rulesQuery.data]);
  const activeRule = useMemo(
    () => rules.find((item) => item.id === selectedRule) ?? rules[0] ?? null,
    [rules, selectedRule],
  );
  const precedenceMap = useMemo(
    () => new Map((precedenceQuery.data ?? []).map((item) => [item.rule_id, item])),
    [precedenceQuery.data],
  );
  const activePrecedence = activeRule ? precedenceMap.get(activeRule.id) : undefined;

  useRegisterPageContext(
    {
      resource_type: 'mock_rule',
      resource_ids: rules.map((r) => r.id),
      selected_resource_ids: activeRule ? [activeRule.id] : [],
      allowed_actions: ['read', 'create', 'test'],
      context_reference: activeRule ? `${activeRule.method} ${activeRule.path_pattern}` : '',
      summary: activeRule ? `Mock 规则：${activeRule.name} (${activeRule.method} ${activeRule.path_pattern})` : 'Mock 服务工作区',
    },
    [rules, activeRule],
  );

  const openCreateModal = (scenarioName?: string) => {
    setEditingRuleId(null);
    setModalInitialRule(null);
    setModalScenarioName(scenarioName);
    setModalOpen(true);
  };

  const openEditModal = (rule: MockRuleOut) => {
    setEditingRuleId(rule.id);
    setModalInitialRule(rule);
    setModalScenarioName(undefined);
    setModalOpen(true);
  };

  const openCloneModal = (rule: MockRuleOut) => {
    setEditingRuleId(null);
    setModalInitialRule({
      ...rule,
      name: `${rule.name}-副本`,
      path_pattern: `${rule.path_pattern}-copy`,
    });
    setModalScenarioName(undefined);
    setModalOpen(true);
  };

  if (!projectId) return <ProjectRequiredState />;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="Mock 服务"
        subtitle="配置路径匹配规则、状态码、模拟延迟与场景状态机，支持重叠冲突预警、干跑试跑与分页日志"
        extra={
          <Space>
            <Button icon={<PlayCircleOutlined />} disabled={!activeRule} onClick={() => setDryRunOpen(true)}>
              规则试跑
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => openCreateModal()}>
              新建 Mock 规则
            </Button>
          </Space>
        }
      />

      <Card size="small">
        <Tabs
          items={[
            {
              key: 'rules',
              label: `Mock 规则 (${rules.length})`,
              children: rulesQuery.isError ? <ErrorState error={rulesQuery.error} onRetry={rulesQuery.refetch} /> : rulesQuery.isPending ? (
                <LoadingState />
              ) : activeRule ? (
                <Space direction="vertical" className="atp-full-width" size={10}>
                  {activePrecedence && (activePrecedence.shadowed_by_rule_ids.length > 0 || activePrecedence.overlaps_with.length > 0) ? (
                    <Alert
                      showIcon
                      type={activePrecedence.shadowed_by_rule_ids.length > 0 ? 'error' : 'warning'}
                      message={
                        activePrecedence.shadowed_by_rule_ids.length > 0
                          ? `当前规则（匹配顺位 #${activePrecedence.priority_rank}）已被前置规则遮蔽，请求将优先命中规则 #${activePrecedence.shadowed_by_rule_ids.join(', #')}`
                          : `当前规则（匹配顺位 #${activePrecedence.priority_rank}）与 ${activePrecedence.overlaps_with.length} 条启用规则存在路径重叠`
                      }
                      description={activePrecedence.overlaps_with.map((o) => `#${o.priority_rank} ${o.name} (${o.path_pattern})`).join('；')}
                    />
                  ) : null}
                  <SplitWorkspace sizes={[26, 36, 38]} minimums={[20, 29, 28]} label="调整 Mock 规则工作区宽度">
                    <Card size="small" title="规则目录（按匹配优先级）">
                      <div className="atp-session-list">
                        {rules.map((rule) => {
                          const prec = precedenceMap.get(rule.id);
                          const shadowed = (prec?.shadowed_by_rule_ids.length ?? 0) > 0;
                          const overlaps = (prec?.overlaps_with.length ?? 0) > 0;
                          return (
                            <Button key={rule.id} type={rule.id === activeRule.id ? 'primary' : 'text'} onClick={() => setSelectedRule(rule.id)}>
                              <Space size={4}>
                                {prec ? <span>#{prec.priority_rank}</span> : null}
                                <span>{rule.name}</span>
                                {shadowed ? <Tag color="red">被遮蔽</Tag> : overlaps ? <Tag color="orange">重叠</Tag> : null}
                              </Space>
                            </Button>
                          );
                        })}
                      </div>
                    </Card>
                    <Card
                      size="small"
                      title="匹配规则"
                      extra={
                        <Space size={2}>
                          <Button size="small" type="link" icon={<EditOutlined />} onClick={() => openEditModal(activeRule)}>编辑</Button>
                          <Button size="small" type="link" icon={<CopyOutlined />} onClick={() => openCloneModal(activeRule)}>克隆</Button>
                          <Popconfirm title="确认删除此 Mock 规则？" onConfirm={() => deleteMutation.mutate(activeRule.id)}>
                            <Button size="small" type="link" danger icon={<DeleteOutlined />} loading={deleteMutation.isPending}>删除</Button>
                          </Popconfirm>
                        </Space>
                      }
                    >
                      <Descriptions size="small" column={1}>
                        <Descriptions.Item label="名称">{activeRule.name}</Descriptions.Item>
                        <Descriptions.Item label="方法"><MethodTag method={activeRule.method} /></Descriptions.Item>
                        <Descriptions.Item label="路径">{activeRule.path_pattern}</Descriptions.Item>
                        <Descriptions.Item label="延迟">{activeRule.delay_ms} ms</Descriptions.Item>
                        {activeRule.scenario_name ? (
                          <Descriptions.Item label="场景流转">
                            <Tag color="geekblue">{activeRule.scenario_name}: {activeRule.required_state || '任意'} → {activeRule.next_state || '保持'}</Tag>
                          </Descriptions.Item>
                        ) : null}
                        <Descriptions.Item label="启用">
                          <Switch
                            checked={activeRule.enabled}
                            size="small"
                            aria-label="启用 Mock 规则"
                            loading={toggleMutation.isPending}
                            onChange={(checked) => toggleMutation.mutate({ ruleId: activeRule.id, enabled: checked })}
                          />
                        </Descriptions.Item>
                      </Descriptions>
                    </Card>
                    <Card size="small" title="响应预览" extra={<Tag>{activeRule.response_status}</Tag>}>
                      <CodeEditor title="响应体" readOnly value={safeJsonStringify(activeRule.response_body)} height={180} />
                    </Card>
                  </SplitWorkspace>
                </Space>
              ) : <EmptyState description="暂无 Mock 规则，可新建路径匹配规则" />,
            },
            {
              key: 'scenarios',
              label: '场景状态机',
              children: (
                <MockScenariosTab
                  projectId={projectId}
                  rules={rules}
                  onCreateScenarioRule={(scenarioName) => openCreateModal(scenarioName)}
                  onEditRule={openEditModal}
                  onDeleteRule={(ruleId) => deleteMutation.mutate(ruleId)}
                />
              ),
            },
            {
              key: 'logs',
              label: '命中日志',
              children: <MockLogsTab projectId={projectId} rules={rules} />,
            },
          ]}
        />
      </Card>

      <MockRuleModal
        open={modalOpen}
        projectId={projectId}
        editingRuleId={editingRuleId}
        initialRule={modalInitialRule}
        initialScenarioName={modalScenarioName}
        onCancel={() => { setModalOpen(false); setEditingRuleId(null); }}
        onSaved={(rule) => {
          setSelectedRule(rule.id);
          invalidateMockQueries();
        }}
      />

      <MockRuleDryRunDrawer projectId={projectId} rule={dryRunOpen ? activeRule : null} onClose={() => setDryRunOpen(false)} />
    </div>
  );
}
