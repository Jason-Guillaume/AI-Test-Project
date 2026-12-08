/**
 * Mock 场景状态机标签页组件：展示运行期场景当前状态、关联规则流转及场景状态重置。
 */
import { DeleteOutlined, EditOutlined, PlusOutlined, ReloadOutlined, UndoOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Popconfirm, Space, Table, Tag } from 'antd';
import { useMemo, useState } from 'react';
import { mockingApi } from '../api/mockingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { MockRuleOut } from '@/shared/api/types';
import { EmptyState, ErrorState, LoadingState } from '@/shared/components/StateViews';

interface ScenarioSummaryRow {
  scenario_name: string;
  current_state: string;
  rules: MockRuleOut[];
}

export function MockScenariosTab({
  projectId,
  rules,
  onCreateScenarioRule,
  onEditRule,
  onDeleteRule,
}: {
  projectId: number;
  rules: MockRuleOut[];
  onCreateScenarioRule: (scenarioName?: string) => void;
  onEditRule: (rule: MockRuleOut) => void;
  onDeleteRule: (ruleId: number) => void;
}) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [resettingName, setResettingName] = useState<string | null>(null);
  const scenariosKey = ['project', projectId, 'mock-scenarios'] as const;

  const scenariosQuery = useQuery({
    queryKey: scenariosKey,
    queryFn: () => mockingApi.listScenarios(projectId),
    enabled: Boolean(projectId),
  });

  const resetMutation = useMutation({
    mutationFn: (scenarioName?: string) => {
      setResettingName(scenarioName ?? '__ALL__');
      return mockingApi.resetScenarios(projectId, scenarioName);
    },
    onSuccess: (res, scenarioName) => {
      const count = res.reset_count ?? 0;
      message.success(scenarioName ? `场景「${scenarioName}」已重置为 Started` : `已重置 ${count} 个场景状态`);
      void queryClient.invalidateQueries({ queryKey: scenariosKey });
    },
    onError: (err) => message.error(getErrorMessage(err, '重置场景状态失败')),
    onSettled: () => setResettingName(null),
  });

  const rows = useMemo<ScenarioSummaryRow[]>(() => {
    const stateMap = new Map((scenariosQuery.data ?? []).map((item) => [item.scenario_name, item.current_state]));
    const rulesByScenario = new Map<string, MockRuleOut[]>();
    for (const rule of rules) {
      if (!rule.scenario_name) continue;
      const list = rulesByScenario.get(rule.scenario_name) ?? [];
      list.push(rule);
      rulesByScenario.set(rule.scenario_name, list);
    }
    const allNames = new Set<string>([...stateMap.keys(), ...rulesByScenario.keys()]);
    return Array.from(allNames)
      .sort()
      .map((name) => ({
        scenario_name: name,
        current_state: stateMap.get(name) ?? 'Started',
        rules: rulesByScenario.get(name) ?? [],
      }));
  }, [scenariosQuery.data, rules]);

  if (scenariosQuery.isPending) return <LoadingState tip="正在加载 Mock 场景状态..." />;
  if (scenariosQuery.isError) return <ErrorState error={scenariosQuery.error} onRetry={scenariosQuery.refetch} />;

  return (
    <Space direction="vertical" className="atp-full-width" size={10}>
      <Space wrap>
        <Button type="primary" size="small" icon={<PlusOutlined />} onClick={() => onCreateScenarioRule()}>
          新建场景流转规则
        </Button>
        <Popconfirm title="确认重置项目下全部 Mock 场景状态为 Started？" onConfirm={() => resetMutation.mutate(undefined)}>
          <Button size="small" icon={<UndoOutlined />} loading={resetMutation.isPending && resettingName === '__ALL__'}>
            重置全部场景
          </Button>
        </Popconfirm>
        <Button size="small" icon={<ReloadOutlined />} loading={scenariosQuery.isFetching} onClick={() => void scenariosQuery.refetch()}>
          刷新状态
        </Button>
      </Space>

      {rows.length === 0 ? (
        <EmptyState
          description="暂无配置了状态机（scenario_name）的 Mock 场景"
          action={<Button type="primary" icon={<PlusOutlined />} onClick={() => onCreateScenarioRule('order_flow')}>创建示例场景规则</Button>}
        />
      ) : (
        <Table<ScenarioSummaryRow>
          size="small"
          rowKey="scenario_name"
          dataSource={rows}
          pagination={false}
          columns={[
            { title: '场景名称', dataIndex: 'scenario_name', width: 180 },
            {
              title: '当前运行状态',
              dataIndex: 'current_state',
              width: 140,
              render: (v: string) => <Tag color={v === 'Started' ? 'blue' : 'gold'}>{v}</Tag>,
            },
            {
              title: '关联规则与状态流转',
              render: (_, row) => (
                <Space direction="vertical" size={4} style={{ width: '100%' }}>
                  {row.rules.length > 0 ? (
                    row.rules.map((r) => (
                      <Space key={r.id} size={6} wrap>
                        <Tag>{r.method}</Tag>
                        <span>{r.name}</span>
                        <Tag color="geekblue">{r.required_state || '任意'} → {r.next_state || '保持'}</Tag>
                        <Button size="small" type="link" icon={<EditOutlined />} onClick={() => onEditRule(r)}>编辑</Button>
                        <Popconfirm
                          title={`确认删除规则「${r.name}」？`}
                          onConfirm={() => {
                            onDeleteRule(r.id);
                            void queryClient.invalidateQueries({ queryKey: queryKeys.mocking.rules(projectId) });
                          }}
                        >
                          <Button size="small" type="link" danger icon={<DeleteOutlined />}>删除</Button>
                        </Popconfirm>
                      </Space>
                    ))
                  ) : (
                    <span>暂无活跃规则绑定</span>
                  )}
                </Space>
              ),
            },
            {
              title: '操作',
              width: 210,
              render: (_, row) => (
                <Space size={4}>
                  <Button size="small" type="link" icon={<PlusOutlined />} onClick={() => onCreateScenarioRule(row.scenario_name)}>
                    追加规则
                  </Button>
                  <Popconfirm title={`重置场景「${row.scenario_name}」状态？`} onConfirm={() => resetMutation.mutate(row.scenario_name)}>
                    <Button
                      size="small"
                      type="link"
                      icon={<UndoOutlined />}
                      loading={resetMutation.isPending && resettingName === row.scenario_name}
                    >
                      重置状态
                    </Button>
                  </Popconfirm>
                </Space>
              ),
            },
          ]}
        />
      )}
    </Space>
  );
}
