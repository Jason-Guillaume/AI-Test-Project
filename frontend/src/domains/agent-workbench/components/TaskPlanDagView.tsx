/**
 * 版本化 DAG 执行计划可视化与动态修订视图：
 * - 基于 @xyflow/react 渲染 Supervisor、角色 Worker、合并/Reviewer 与人工审核节点；
 * - 支持版本切换、缩放适应视图、点击节点高亮上下游依赖、节点详情检查器；
 * - 支持一键「确认计划」与动态新增未开始节点生成 v+1 修订版本。
 */
import { CheckCircleOutlined, PlusOutlined } from '@ant-design/icons';
import { Background, Controls, MiniMap, ReactFlow } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { Alert, Button, Card, Descriptions, Form, Input, Modal, Select, Space, Tag, Typography } from 'antd';
import { useMemo, useState } from 'react';
import type { PlanEdgeSpec, PlanNodeSpec, PlanRevision, SuperAgentTask, WorkerRun } from '../api/superagentApi';
import {
  buildPlanDagGraph,
  HUMAN_GATE_NODE_ID,
  REVIEWER_NODE_ID,
  ROLE_TEMPLATE_OPTIONS,
  SUPERVISOR_NODE_ID,
} from './planDagLayout';
import { EmptyState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { safeJsonStringify } from '@/shared/lib/formatters';

interface TaskPlanDagViewProps {
  task: SuperAgentTask;
  plans: PlanRevision[];
  workers: WorkerRun[];
  confirming: boolean;
  revising: boolean;
  onConfirmPlan: (planVersion: number) => void;
  onRevisePlan: (nodes: PlanNodeSpec[], edges: PlanEdgeSpec[]) => Promise<boolean>;
}

interface AddNodeFormValues {
  node_key: string;
  title: string;
  role_template: string;
  depends_on?: string[];
  produces_artifact_type?: string;
}

export function TaskPlanDagView({
  task,
  plans,
  workers,
  confirming,
  revising,
  onConfirmPlan,
  onRevisePlan,
}: TaskPlanDagViewProps) {
  const [selectedVersion, setSelectedVersion] = useState<number>();
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [addModalOpen, setAddModalOpen] = useState(false);
  const [form] = Form.useForm<AddNodeFormValues>();

  const sortedPlans = useMemo(() => [...plans].sort((a, b) => b.version_no - a.version_no), [plans]);
  const activePlan = sortedPlans.find((p) => p.version_no === selectedVersion) ?? sortedPlans[0];
  const latestPlan = sortedPlans[0];

  const graph = useMemo(() => {
    if (!activePlan) return null;
    return buildPlanDagGraph(task, activePlan, workers, selectedNodeId);
  }, [task, activePlan, workers, selectedNodeId]);

  if (!activePlan || !graph) {
    return (
      <EmptyState
        description={
          task.mode === 'direct'
            ? '当前任务为快速直聊模式，未生成多 Worker 执行计划。'
            : '当前任务尚未生成版本化 DAG 计划。'
        }
      />
    );
  }

  const canConfirm = activePlan.status === 'draft' || task.phase === 'waiting_input';
  const selectedPlanNode = activePlan.nodes_json.find((n) => n.node_key === selectedNodeId);
  const selectedWorker = workers.find(
    (w) => w.node_key === selectedNodeId && w.plan_version === activePlan.version_no,
  );

  async function handleAddNode(values: AddNodeFormValues) {
    if (!latestPlan) return;
    const roleMeta = ROLE_TEMPLATE_OPTIONS.find((r) => r.value === values.role_template);
    const deps = values.depends_on ?? [];
    const newNode: PlanNodeSpec = {
      node_key: values.node_key.trim(),
      title: values.title.trim(),
      role_template: values.role_template,
      depends_on: deps,
      produces_artifact_type: values.produces_artifact_type || roleMeta?.artifactType || null,
      inputs: { added_via: 'dag_workbench' },
    };
    const nextNodes = [...latestPlan.nodes_json, newNode];
    const nextEdges: PlanEdgeSpec[] = [
      ...latestPlan.edges_json,
      ...deps.map((source) => ({ source, target: newNode.node_key })),
    ];
    const ok = await onRevisePlan(nextNodes, nextEdges);
    if (ok) {
      form.resetFields();
      setAddModalOpen(false);
      setSelectedVersion(undefined);
      setSelectedNodeId(newNode.node_key);
    }
  }

  return (
    <Space direction="vertical" size={12} className="atp-full-width">
      <div className="atp-toolbar" style={{ marginBottom: 0 }}>
        <Space wrap size={8}>
          <Select
            size="small"
            aria-label="选择计划版本"
            value={activePlan.version_no}
            style={{ width: 170 }}
            onChange={(ver) => setSelectedVersion(ver)}
            options={sortedPlans.map((p) => ({
              value: p.version_no,
              label: `计划 v${p.version_no} (${p.status})`,
            }))}
          />
          <StatusTag value={activePlan.status} />
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            创建角色：{activePlan.created_by_role} · 节点数：{activePlan.nodes_json.length}
          </Typography.Text>
        </Space>
        <Space wrap size={8}>
          <Button
            size="small"
            icon={<PlusOutlined />}
            disabled={!latestPlan || ['cancelled'].includes(task.phase)}
            onClick={() => setAddModalOpen(true)}
          >
            新增未开始节点 (v+1)
          </Button>
          {canConfirm ? (
            <Button
              size="small"
              type="primary"
              icon={<CheckCircleOutlined />}
              loading={confirming}
              onClick={() => onConfirmPlan(activePlan.version_no)}
            >
              确认计划并启动
            </Button>
          ) : null}
        </Space>
      </div>

      {activePlan.validation_errors_json.length > 0 ? (
        <Alert type="error" showIcon message={`计划校验错误：${activePlan.validation_errors_json.join('；')}`} />
      ) : null}

      <div style={{ height: 340, borderRadius: 8, border: '1px solid var(--atp-border)', overflow: 'hidden' }}>
        <ReactFlow
          key={`${activePlan.id}-${activePlan.version_no}`}
          nodes={graph.nodes}
          edges={graph.edges}
          fitView
          nodesConnectable={false}
          onNodeClick={(_evt, node) => setSelectedNodeId((prev) => (prev === node.id ? null : node.id))}
          onPaneClick={() => setSelectedNodeId(null)}
        >
          <Background gap={16} color="var(--atp-border)" />
          <Controls />
          <MiniMap pannable zoomable />
        </ReactFlow>
      </div>

      <Card size="small" title={selectedNodeId ? `节点检查器：${selectedNodeId}` : '节点详情检查器'}>
        {!selectedNodeId ? (
          <Typography.Text type="secondary">点击画布中的任意节点，可高亮上下游依赖并查看执行配置。</Typography.Text>
        ) : selectedNodeId === SUPERVISOR_NODE_ID || selectedNodeId === REVIEWER_NODE_ID || selectedNodeId === HUMAN_GATE_NODE_ID ? (
          <Descriptions size="small" column={2}>
            <Descriptions.Item label="节点类型">
              {selectedNodeId === SUPERVISOR_NODE_ID ? 'Supervisor 总控调度' : selectedNodeId === REVIEWER_NODE_ID ? '合并与独立 Reviewer 复审' : '人工终审与业务入库门禁'}
            </Descriptions.Item>
            <Descriptions.Item label="当前任务阶段"><StatusTag value={task.phase} /></Descriptions.Item>
            <Descriptions.Item label="上游依赖">{graph.upstreamIds.join(', ') || '无'}</Descriptions.Item>
            <Descriptions.Item label="下游影响">{graph.downstreamIds.join(', ') || '无'}</Descriptions.Item>
          </Descriptions>
        ) : selectedPlanNode ? (
          <Descriptions size="small" column={2}>
            <Descriptions.Item label="节点标题">{selectedPlanNode.title}</Descriptions.Item>
            <Descriptions.Item label="角色模板"><Tag color="cyan">{selectedPlanNode.role_template}</Tag></Descriptions.Item>
            <Descriptions.Item label="运行状态">
              <StatusTag value={selectedWorker?.phase ?? 'queued'} />
              {selectedWorker?.actual_model_name ? ` (${selectedWorker.actual_model_name})` : ''}
            </Descriptions.Item>
            <Descriptions.Item label="预期产物">{selectedPlanNode.produces_artifact_type ?? '中间分析数据'}</Descriptions.Item>
            <Descriptions.Item label="上游依赖">{graph.upstreamIds.filter((x) => x !== SUPERVISOR_NODE_ID).join(', ') || '无'}</Descriptions.Item>
            <Descriptions.Item label="下游影响">{graph.downstreamIds.filter((x) => !x.startsWith('__')).join(', ') || '合并复审'}</Descriptions.Item>
            <Descriptions.Item label="工具范围" span={2}>
              {(selectedPlanNode.tool_scope ?? []).map((t) => <Tag key={t}>{t}</Tag>)}
              {!(selectedPlanNode.tool_scope ?? []).length ? '默认角色只读工具集' : null}
            </Descriptions.Item>
            <Descriptions.Item label="节点输入" span={2}>
              <pre style={{ margin: 0, maxHeight: 80, overflow: 'auto', fontSize: 11 }}>
                {safeJsonStringify(selectedPlanNode.inputs ?? {})}
              </pre>
            </Descriptions.Item>
          </Descriptions>
        ) : null}
      </Card>

      <Modal
        title="新增未开始计划节点（生成修订版本 v+1）"
        open={addModalOpen}
        confirmLoading={revising}
        onCancel={() => setAddModalOpen(false)}
        onOk={() => form.submit()}
      >
        <Form<AddNodeFormValues> form={form} layout="vertical" onFinish={(vals) => void handleAddNode(vals)}>
          <Form.Item name="node_key" label="节点唯一键 (node_key)" rules={[{ required: true, message: '请输入节点键' }]}>
            <Input placeholder="例如：security_review" />
          </Form.Item>
          <Form.Item name="title" label="节点标题" rules={[{ required: true, message: '请输入节点标题' }]}>
            <Input placeholder="例如：安全权限与越界校验分析" />
          </Form.Item>
          <Form.Item name="role_template" label="角色模板" rules={[{ required: true, message: '请选择角色模板' }]}>
            <Select options={ROLE_TEMPLATE_OPTIONS.map((r) => ({ value: r.value, label: `${r.label} (${r.value})` }))} />
          </Form.Item>
          <Form.Item name="depends_on" label="前置依赖节点">
            <Select
              mode="multiple"
              allowClear
              placeholder="可选：留空则从 Supervisor 并行启动"
              options={(latestPlan?.nodes_json ?? []).map((n) => ({ value: n.node_key, label: `${n.title} (${n.node_key})` }))}
            />
          </Form.Item>
          <Form.Item name="produces_artifact_type" label="产出草稿类型（可选）">
            <Input placeholder="留空按角色默认（如 test_case / script / defect）" />
          </Form.Item>
        </Form>
      </Modal>
    </Space>
  );
}
