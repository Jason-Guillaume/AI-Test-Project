/**
 * 协作工作台右栏：任务级调度控制栏（暂停/恢复/取消/重启恢复）与 5 个协同视图 Tab。
 */
import {
  PauseCircleOutlined,
  PlayCircleOutlined,
  RedoOutlined,
  StopOutlined,
} from '@ant-design/icons';
import { Alert, App, Badge, Button, Card, Space, Tabs, Tag, Typography } from 'antd';
import type {
  PlanEdgeSpec,
  PlanNodeSpec,
  SuperAgentEventEnvelope,
  TaskDetailResponse,
  WorkerControlAction,
} from '../api/superagentApi';
import { ArtifactReviewPanel } from './ArtifactReviewPanel';
import { TaskPageContextView, TaskTraceView } from './TaskContextAndTraceTabs';
import { TaskPartitionsPanel } from './TaskPartitionsPanel';
import { TaskPlanDagView } from './TaskPlanDagView';
import { WorkerExecutionPanel } from './WorkerExecutionPanel';
import { StatusTag } from '@/shared/components/StatusTag';

interface WorkbenchRightPaneProps {
  projectId: number;
  detail: TaskDetailResponse;
  liveEvents: SuperAgentEventEnvelope[];
  hasOlderEvents?: boolean;
  loadingOlder?: boolean;
  onLoadOlderEvents?: () => void | Promise<void>;
  activeTab: string;
  selectedArtifactId: number | null;
  taskActionBusy: boolean;
  busyWorkerId: number | null;
  confirmingPlan: boolean;
  revisingPlan: boolean;
  onTabChange: (tab: string) => void;
  onSelectArtifact: (id: number) => void;
  onTaskControl: (action: 'pause' | 'resume' | 'cancel' | 'recover') => void;
  onControlWorker: (workerId: number, action: WorkerControlAction) => void;
  onConfirmPlan: (planVersion: number) => void;
  onRevisePlan: (nodes: PlanNodeSpec[], edges: PlanEdgeSpec[]) => Promise<boolean>;
  onRefreshAll: () => void;
}

const TERMINAL_PHASES = new Set(['completed', 'failed', 'partially_failed', 'cancelled', 'timed_out']);

export function WorkbenchRightPane({
  projectId,
  detail,
  liveEvents,
  hasOlderEvents = false,
  loadingOlder = false,
  onLoadOlderEvents,
  activeTab,
  selectedArtifactId,
  taskActionBusy,
  busyWorkerId,
  confirmingPlan,
  revisingPlan,
  onTabChange,
  onSelectArtifact,
  onTaskControl,
  onControlWorker,
  onConfirmPlan,
  onRevisePlan,
  onRefreshAll,
}: WorkbenchRightPaneProps) {
  const { modal } = App.useApp();
  const { task, plans, workers, artifacts } = detail;
  const isTerminal = TERMINAL_PHASES.has(task.phase);
  const isPauseRequested = task.phase === 'pause_requested';
  const isPaused = task.phase === 'paused';

  const canPause = !isTerminal && !isPaused && !isPauseRequested;
  const canResume = isPaused || isPauseRequested;
  const canCancel = !isTerminal;
  const canRecover = ['running', 'partially_failed', 'failed', 'timed_out', 'pause_requested'].includes(task.phase);

  function confirmControl(action: 'pause' | 'resume' | 'cancel' | 'recover') {
    if (action === 'resume' || action === 'recover') {
      onTaskControl(action);
      return;
    }
    modal.confirm({
      title: action === 'cancel' ? `确认取消任务 #${task.id}？` : `确认暂停任务 #${task.id}？`,
      content: action === 'cancel'
        ? '取消后未完成的 Worker 将停止执行，已保存的草稿与对话记录仍会保留。'
        : '暂停请求将等待当前步骤到达安全检查点后停驻，之后可随时恢复。',
      okText: action === 'cancel' ? '确认取消' : '确认暂停',
      okButtonProps: action === 'cancel' ? { danger: true } : undefined,
      cancelText: '返回',
      onOk: () => onTaskControl(action),
    });
  }

  return (
    <Space direction="vertical" size={12} className="atp-full-width">
      <Card size="small">
        <Space direction="vertical" size={8} className="atp-full-width">
          <div className="atp-toolbar" style={{ marginBottom: 0 }}>
            <Space wrap size={8}>
              <Typography.Text strong>任务 #{task.id}</Typography.Text>
              <StatusTag value={task.phase} />
              <Tag>计划 v{task.current_plan_version}</Tag>
              <Tag>并发 ≤ {task.max_concurrency}</Tag>
            </Space>
            <Space wrap size={6}>
              <Button size="small" icon={<PauseCircleOutlined />} loading={taskActionBusy} disabled={!canPause} onClick={() => confirmControl('pause')}>
                {isPauseRequested ? '暂停请求中…' : '暂停'}
              </Button>
              <Button size="small" type="primary" ghost icon={<PlayCircleOutlined />} loading={taskActionBusy} disabled={!canResume} onClick={() => confirmControl('resume')}>
                恢复
              </Button>
              <Button size="small" danger icon={<StopOutlined />} loading={taskActionBusy} disabled={!canCancel} onClick={() => confirmControl('cancel')}>
                取消
              </Button>
              <Button size="small" icon={<RedoOutlined />} loading={taskActionBusy} disabled={!canRecover} onClick={() => confirmControl('recover')}>
                重启恢复
              </Button>
            </Space>
          </div>
          {isPauseRequested ? (
            <Alert
              type="warning"
              showIcon
              message="任务已进入 pause_requested 状态，正等待运行中的 Worker 到达安全检查点后停驻。"
            />
          ) : task.status_reason ? (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              状态说明：{task.status_reason}
            </Typography.Text>
          ) : null}
        </Space>
      </Card>

      <Card size="small">
        <Tabs
          activeKey={activeTab}
          onChange={onTabChange}
          size="small"
          items={[
            {
              key: 'workers',
              label: (
                <Space size={4}>
                  <span>执行监控</span>
                  <Badge count={workers.length} size="small" color="#0f766e" />
                </Space>
              ),
              children: (
                <WorkerExecutionPanel
                  task={task}
                  workers={workers}
                  events={liveEvents}
                  busyWorkerId={busyWorkerId}
                  onControlWorker={onControlWorker}
                />
              ),
            },
            {
              key: 'dag',
              label: `计划 (v${task.current_plan_version})`,
              children: (
                <TaskPlanDagView
                  task={task}
                  plans={plans}
                  workers={workers}
                  confirming={confirmingPlan}
                  revising={revisingPlan}
                  onConfirmPlan={onConfirmPlan}
                  onRevisePlan={onRevisePlan}
                />
              ),
            },
            {
              key: 'artifacts',
              label: (
                <Space size={4}>
                  <span>草稿</span>
                  <Badge count={artifacts.length} size="small" color="#0284c7" />
                </Space>
              ),
              children: (
                <ArtifactReviewPanel
                  projectId={projectId}
                  artifacts={artifacts}
                  selectedArtifactId={selectedArtifactId}
                  onSelectArtifact={onSelectArtifact}
                  onArtifactChanged={onRefreshAll}
                />
              ),
            },
            {
              key: 'partitions',
              label: '分片与覆盖',
              children: (
                <TaskPartitionsPanel
                  projectId={projectId}
                  taskId={task.id}
                  onSelectArtifact={(aid) => { onSelectArtifact(aid); onTabChange('artifacts'); }}
                  onRefreshAll={onRefreshAll}
                />
              ),
            },
            {
              key: 'context',
              label: '上下文',
              children: <TaskPageContextView task={task} />,
            },
            {
              key: 'trace',
              label: '诊断',
              children: (
                <TaskTraceView
                  projectId={projectId}
                  task={task}
                  taskId={task.id}
                  liveEvents={liveEvents}
                  hasOlderEvents={hasOlderEvents}
                  loadingOlder={loadingOlder}
                  onLoadOlderEvents={onLoadOlderEvents}
                />
              ),
            },
          ]}
        />
      </Card>
    </Space>
  );
}
