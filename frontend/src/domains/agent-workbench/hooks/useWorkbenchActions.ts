/**
 * SuperAgent 协作工作台动作封装 Hook：
 * 统一管理 Supervisor 对话、任务级调度（暂停/恢复/取消/重启恢复）、单 Worker 控制、计划确认/修订与人工响应。
 */
import { App } from 'antd';
import { useState } from 'react';
import {
  superagentApi,
  type HumanDecision,
  type PlanEdgeSpec,
  type PlanNodeSpec,
  type WorkerControlAction,
} from '../api/superagentApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { PageContextState } from '@/shared/context/PageContext';

interface UseWorkbenchActionsOptions {
  projectId: number;
  activeTaskId?: number;
  pageContext: PageContextState;
  onRefresh: () => Promise<void>;
  onBumpStream: () => void;
}

export function useWorkbenchActions({
  projectId,
  activeTaskId,
  pageContext,
  onRefresh,
  onBumpStream,
}: UseWorkbenchActionsOptions) {
  const { message } = App.useApp();
  const [sendingChat, setSendingChat] = useState(false);
  const [taskActionBusy, setTaskActionBusy] = useState(false);
  const [busyWorkerId, setBusyWorkerId] = useState<number | null>(null);
  const [confirmingPlan, setConfirmingPlan] = useState(false);
  const [revisingPlan, setRevisingPlan] = useState(false);
  const [respondingReqId, setRespondingReqId] = useState<number | null>(null);

  async function sendChat(text: string): Promise<boolean> {
    if (!activeTaskId) return false;
    setSendingChat(true);
    try {
      await superagentApi.chatWithSupervisor(projectId, activeTaskId, {
        message: text,
        page_context: pageContext.resource_type || pageContext.extra_refs.length ? { ...pageContext } : undefined,
      });
      await onRefresh();
      return true;
    } catch (cause) {
      message.error(getErrorMessage(cause));
      return false;
    } finally {
      setSendingChat(false);
    }
  }

  async function controlTask(action: 'pause' | 'resume' | 'cancel' | 'recover') {
    if (!activeTaskId) return;
    setTaskActionBusy(true);
    try {
      if (action === 'pause') {
        const updated = await superagentApi.pauseTask(projectId, activeTaskId);
        message.info(updated.phase === 'pause_requested' ? '已请求暂停，等待安全检查点停驻' : '任务已安全暂停');
      } else if (action === 'resume') {
        await superagentApi.resumeTask(projectId, activeTaskId);
        message.success('任务已恢复并发调度');
        onBumpStream();
      } else if (action === 'cancel') {
        await superagentApi.cancelTask(projectId, activeTaskId);
        message.warning('任务已取消（已完成分支产物已保留）');
      } else {
        const res = await superagentApi.recoverTask(projectId, activeTaskId);
        message.success(`恢复完成：自动重入队 ${res.recovered_worker_ids.length} 项，需手动核查 ${res.manual_retry_required.length} 项`);
        onBumpStream();
      }
      await onRefresh();
    } catch (cause) {
      message.error(getErrorMessage(cause));
    } finally {
      setTaskActionBusy(false);
    }
  }

  async function controlWorker(workerId: number, action: WorkerControlAction) {
    if (!activeTaskId) return;
    setBusyWorkerId(workerId);
    try {
      const updated = await superagentApi.controlWorker(projectId, activeTaskId, workerId, action);
      const tips: Record<WorkerControlAction, string> = {
        pause: updated.phase === 'pause_requested' ? '已发送 Worker 暂停请求，等待检查点停驻' : 'Worker 已暂停',
        cancel: 'Worker 已取消',
        retry: '已触发单 Worker 隔离重试（保留兄弟节点产物）',
      };
      message.success(tips[action]);
      if (action === 'retry') onBumpStream();
      await onRefresh();
    } catch (cause) {
      message.error(getErrorMessage(cause));
    } finally {
      setBusyWorkerId(null);
    }
  }

  async function confirmPlan(planVersion: number) {
    if (!activeTaskId) return;
    setConfirmingPlan(true);
    try {
      await superagentApi.confirmPlan(projectId, activeTaskId, { plan_version: planVersion });
      message.success(`计划 v${planVersion} 已确认并启动后台并发调度`);
      onBumpStream();
      await onRefresh();
    } catch (cause) {
      message.error(getErrorMessage(cause));
    } finally {
      setConfirmingPlan(false);
    }
  }

  async function revisePlan(nodes: PlanNodeSpec[], edges: PlanEdgeSpec[]): Promise<boolean> {
    if (!activeTaskId) return false;
    setRevisingPlan(true);
    try {
      const res = await superagentApi.revisePlan(projectId, activeTaskId, { nodes, edges });
      message.success(`已生成修订计划 v${res.plan.version_no}（新增 ${res.revision_impact.added_nodes.length} 节点）`);
      onBumpStream();
      await onRefresh();
      return true;
    } catch (cause) {
      message.error(getErrorMessage(cause));
      return false;
    } finally {
      setRevisingPlan(false);
    }
  }

  async function respondHuman(
    reqId: number,
    decision: HumanDecision,
    responseJson?: Record<string, unknown>,
    comment?: string,
  ) {
    setRespondingReqId(reqId);
    try {
      await superagentApi.respondInbox(projectId, reqId, {
        decision,
        response_json: responseJson ?? null,
        comment: comment ?? '',
      });
      message.success('已提交处理结果，任务继续推进');
      onBumpStream();
      await onRefresh();
    } catch (cause) {
      message.error(getErrorMessage(cause));
    } finally {
      setRespondingReqId(null);
    }
  }

  return {
    sendingChat,
    taskActionBusy,
    busyWorkerId,
    confirmingPlan,
    revisingPlan,
    respondingReqId,
    sendChat,
    controlTask,
    controlWorker,
    confirmPlan,
    revisePlan,
    respondHuman,
  };
}
