/**
 * SuperAgent 人工介入单条事项卡片：
 * 覆盖 4 类事项（plan_confirm / missing_input / risk_approval / artifact_review），
 * 展示请求 Worker、受影响节点与继续运行分支、风险等级与脱敏参数，支持真实响应与一键回跳。
 */
import { CheckOutlined, CloseOutlined, ExclamationCircleOutlined, FileSearchOutlined, LinkOutlined, SendOutlined, ShareAltOutlined } from '@ant-design/icons';
import { Alert, Button, Card, Input, Space, Tag, Typography } from 'antd';
import { useState } from 'react';
import type { HumanDecision, HumanRequest } from '../api/superagentApi';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime, safeJsonStringify } from '@/shared/lib/formatters';

interface HumanRequestCardProps {
  item: HumanRequest;
  loading: boolean;
  onRespond: (reqId: number, decision: HumanDecision, responseJson?: Record<string, unknown>, comment?: string) => Promise<void>;
  onOpenTask: (taskId: number, tab?: string, artifactId?: number | null) => void;
}

const TYPE_META: Record<string, { label: string; color: string }> = {
  plan_confirm: { label: '计划确认', color: 'blue' },
  missing_input: { label: '缺失信息补充', color: 'gold' },
  risk_approval: { label: '高风险审批', color: 'volcano' },
  artifact_review: { label: '产物审核入库', color: 'cyan' },
};

function extractBranchInfo(payload: Record<string, unknown>): { nodes: string[]; continueBranch: string } {
  const nodes: string[] = [];
  if (Array.isArray(payload.nodes)) {
    for (const n of payload.nodes) {
      if (n && typeof n === 'object') {
        const rec = n as Record<string, unknown>;
        nodes.push(String(rec.title ?? rec.node_key ?? ''));
      } else if (typeof n === 'string') {
        nodes.push(n);
      }
    }
  }
  if (typeof payload.node_key === 'string') nodes.push(payload.node_key);
  if (Array.isArray(payload.affected_nodes)) {
    for (const n of payload.affected_nodes) nodes.push(String(n));
  }
  const continueBranch = String(
    payload.continue_branch ?? payload.downstream_branch ?? payload.parallel_branches ?? '',
  );
  return { nodes: Array.from(new Set(nodes.filter(Boolean))), continueBranch };
}

export function HumanRequestCard({ item, loading, onRespond, onOpenTask }: HumanRequestCardProps) {
  const [inputText, setInputText] = useState('');
  const [comment, setComment] = useState('');

  const typeMeta = TYPE_META[item.request_type] ?? { label: item.request_type, color: 'default' };
  const payload = (item.payload_json ?? {}) as Record<string, unknown>;
  const branchInfo = extractBranchInfo(payload);
  const approvalStatus = typeof payload.approval_status === 'string' ? payload.approval_status : '';
  const isUncertain = Boolean(payload.outcome_uncertain || approvalStatus === 'uncertain');
  const toolName = typeof payload.tool_name === 'string' ? payload.tool_name : '';
  const toolTarget = typeof payload.tool_source === 'string' ? payload.tool_source : '';
  const isPending = item.status === 'pending';

  return (
    <Card
      size="small"
      style={{ borderColor: isPending ? 'var(--atp-warning)' : 'var(--atp-border)' }}
      title={(
        <Space wrap size={6}>
          <Tag color={typeMeta.color}>{typeMeta.label}</Tag>
          <Typography.Text strong>{item.title}</Typography.Text>
          {isUncertain ? <Tag color="warning" icon={<ExclamationCircleOutlined />}>结果不确定</Tag> : null}
          {toolName ? <Tag color="blue">{toolName}{toolTarget ? ` (${toolTarget})` : ''}</Tag> : null}
          <Tag>任务 #{item.task_id}</Tag>
          {item.bound_revision > 0 ? <Tag>绑定版本 v{item.bound_revision}</Tag> : null}
        </Space>
      )}
      extra={(
        <Space size={6}>
          <StatusTag value={item.risk_level} />
          <StatusTag value={approvalStatus || item.status} />
        </Space>
      )}
    >
      <Space direction="vertical" size={8} className="atp-full-width">
        <Typography.Text>{item.prompt}</Typography.Text>

        <Space wrap size={12} style={{ fontSize: 12 }}>
          <span>请求来源：<strong>{item.requested_by_worker || 'supervisor'}</strong></span>
          {item.worker_run_id ? <span>Worker 实例：#{item.worker_run_id}</span> : null}
          <span>创建时间：{formatDateTime(item.created_at)}</span>
        </Space>

        {item.impact_summary ? (
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            影响范围：{item.impact_summary}
          </Typography.Text>
        ) : null}

        {branchInfo.nodes.length > 0 || branchInfo.continueBranch ? (
          <Space wrap size={6} style={{ fontSize: 12 }}>
            {branchInfo.nodes.length > 0 ? (
              <>
                <Typography.Text type="secondary">受影响节点：</Typography.Text>
                {branchInfo.nodes.slice(0, 8).map((n) => <Tag key={n}>{n}</Tag>)}
              </>
            ) : null}
            {branchInfo.continueBranch ? (
              <Tag color="green">并行继续分支：{branchInfo.continueBranch}</Tag>
            ) : null}
          </Space>
        ) : null}

        <details className="atp-tool-event" style={{ paddingBlock: 2 }}>
          <summary>查看脱敏参数与上下文负载 (payload_json)</summary>
          <pre>{safeJsonStringify(item.payload_json)}</pre>
        </details>

        {isPending ? (
          <Space direction="vertical" size={8} className="atp-full-width">
            {item.request_type === 'missing_input' ? (
              <Input.TextArea
                rows={2}
                placeholder="请填写缺失的业务规则、边界约束或环境前置说明…"
                value={inputText}
                onChange={(e) => setInputText(e.target.value)}
              />
            ) : (
              <Input
                size="small"
                placeholder="可选：填写审批意见或退回返修说明"
                value={comment}
                onChange={(e) => setComment(e.target.value)}
              />
            )}

            <Space wrap size={8}>
              {isUncertain ? (
                <>
                  <Alert
                    type="warning"
                    showIcon
                    className="atp-full-width"
                    message="外部执行结果不确定，请先核对目标系统后再决定，禁止直接重复执行"
                  />
                  <Button size="small" type="primary" icon={<CheckOutlined />} loading={loading}
                    onClick={() => void onRespond(item.id, 'approve', { reconciliation: 'confirmed_succeeded' }, comment.trim() || '人工核对确认已完成')}>
                    核对确认已完成
                  </Button>
                  <Button size="small" danger icon={<CloseOutlined />} loading={loading}
                    onClick={() => void onRespond(item.id, 'reject', { reconciliation: 'escalated' }, comment.trim() || '升级人工处理并中止')}>
                    升级人工处理
                  </Button>
                </>
              ) : item.request_type === 'missing_input' ? (
                <>
                  <Button size="small" type="primary" icon={<SendOutlined />} loading={loading} disabled={!inputText.trim()}
                    onClick={() => void onRespond(item.id, 'submit', { rule: inputText.trim(), answer: inputText.trim() }, inputText.trim())}>
                    提交缺失规则并继续执行
                  </Button>
                  <Button size="small" danger icon={<CloseOutlined />} loading={loading}
                    onClick={() => void onRespond(item.id, 'reject', undefined, inputText.trim() || '人工跳过该补充项')}>
                    拒绝/跳过
                  </Button>
                </>
              ) : item.request_type === 'artifact_review' ? (
                <>
                  <Button size="small" type="primary" icon={<FileSearchOutlined />} onClick={() => onOpenTask(item.task_id, 'artifacts', item.artifact_id)}>
                    跳转产物编辑器审核入库
                  </Button>
                  <Button size="small" danger icon={<CloseOutlined />} loading={loading}
                    onClick={() => void onRespond(item.id, 'reject', undefined, comment.trim() || '退回返修')}>
                    退回返修
                  </Button>
                </>
              ) : (
                <>
                  <Button size="small" type="primary" icon={<CheckOutlined />} loading={loading}
                    onClick={() => void onRespond(item.id, 'approve', undefined, comment.trim())}>
                    {item.request_type === 'plan_confirm' ? '确认计划并启动' : '批准风险操作'}
                  </Button>
                  <Button size="small" danger icon={<CloseOutlined />} loading={loading}
                    onClick={() => void onRespond(item.id, 'reject', undefined, comment.trim() || '人工拒绝')}>
                    拒绝
                  </Button>
                  {item.request_type === 'plan_confirm' ? (
                    <Button size="small" icon={<ShareAltOutlined />} onClick={() => onOpenTask(item.task_id, 'dag')}>查看 DAG 计划图</Button>
                  ) : null}
                </>
              )}
              <Button size="small" type="link" icon={<LinkOutlined />} onClick={() => onOpenTask(item.task_id)}>跳转原任务</Button>
            </Space>
          </Space>
        ) : (
          <Space wrap size={8}>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              处理时间：{formatDateTime(item.decided_at)}
              {item.response_json?.comment ? ` · 意见：${String(item.response_json.comment)}` : ''}
            </Typography.Text>
            {item.artifact_id ? (
              <Button size="small" type="link" onClick={() => onOpenTask(item.task_id, 'artifacts', item.artifact_id)}>
                查看关联产物
              </Button>
            ) : null}
            <Button size="small" type="link" icon={<LinkOutlined />} onClick={() => onOpenTask(item.task_id)}>
              查看原任务
            </Button>
          </Space>
        )}
      </Space>
    </Card>
  );
}
