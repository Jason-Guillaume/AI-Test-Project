/**
 * SuperAgent 对话流内嵌人工介入卡片：
 * 展示补充规则、产物审阅、高风险审批与执行结果不确定态，区分允许的下一步动作（杜绝不确定态盲目重试）。
 */
import { CheckCircleOutlined, CloseCircleOutlined, ExclamationCircleOutlined, FileSearchOutlined } from '@ant-design/icons';
import { Alert, Button, Card, Input, Space, Tag, Typography } from 'antd';
import { useState } from 'react';
import type { HumanDecision, HumanRequest } from '../api/superagentTypes';
import { StatusTag } from '@/shared/components/StatusTag';
import { safeJsonStringify } from '@/shared/lib/formatters';

interface ConversationInlineRequestsProps {
  requests: HumanRequest[];
  respondingReqId?: number | null;
  onRespondHuman?: (
    reqId: number, decision: HumanDecision, responseJson?: Record<string, unknown>, comment?: string,
  ) => Promise<void>;
  onOpenWorkspaceTab?: (tabKey: string, artifactId?: number) => void;
}

export function ConversationInlineRequests({
  requests, respondingReqId, onRespondHuman, onOpenWorkspaceTab,
}: ConversationInlineRequestsProps) {
  const [answers, setAnswers] = useState<Record<number, string>>({});
  const pendingReqs = requests.filter((r) => r.status === 'pending');
  if (pendingReqs.length === 0) return null;

  return (
    <>
      {pendingReqs.map((req) => {
        const payload = (req.payload_json ?? {}) as Record<string, unknown>;
        const approvalStatus = typeof payload.approval_status === 'string' ? payload.approval_status : '';
        const isUncertain = Boolean(payload.outcome_uncertain || approvalStatus === 'uncertain');
        const isExecuting = approvalStatus === 'executing';
        const isCompleted = approvalStatus === 'executed' || approvalStatus === 'completed';
        const toolName = typeof payload.tool_name === 'string' ? payload.tool_name : '';
        const target = typeof payload.tool_source === 'string' ? payload.tool_source : '';
        const argsRedacted = payload.args_redacted as Record<string, unknown> | undefined;

        return (
          <Card key={req.id} size="small" className="atp-inline-request-card">
            <Space direction="vertical" size={6} className="atp-full-width">
              <Space style={{ justifyContent: 'space-between', width: '100%' }} wrap>
                <Space size={6} wrap>
                  <Typography.Text strong>{req.title}</Typography.Text>
                  {isUncertain ? <Tag color="warning" icon={<ExclamationCircleOutlined />}>结果不确定</Tag> : null}
                  {isExecuting ? <StatusTag value="executing" /> : null}
                  {isCompleted ? <StatusTag value="executed" /> : null}
                  {toolName ? <Tag color="blue">{toolName}{target ? ` (${target})` : ''}</Tag> : null}
                </Space>
                <StatusTag value={req.risk_level} />
              </Space>
              <Typography.Text style={{ fontSize: 13.5 }}>{req.prompt}</Typography.Text>
              {req.impact_summary ? (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>影响范围：{req.impact_summary}</Typography.Text>
              ) : null}
              {argsRedacted && Object.keys(argsRedacted).length > 0 ? (
                <pre style={{ margin: 0, padding: 6, background: 'var(--atp-subtle)', borderRadius: 4, fontSize: 11, maxHeight: 96, overflow: 'auto' }}>
                  {safeJsonStringify(argsRedacted)}
                </pre>
              ) : null}
              {isUncertain ? (
                <>
                  <Alert
                    type="warning"
                    showIcon
                    message="外部副作用可能已经发生，禁止直接重复执行"
                    description="请先核对目标系统实际状态后，选择「确认已完成」或「人工升级/终止」，不可盲目重试。"
                  />
                  {onRespondHuman ? (
                    <Space size={8} wrap>
                      <Button
                        size="small" type="primary" loading={respondingReqId === req.id}
                        onClick={() => void onRespondHuman(req.id, 'approve', { reconciliation: 'confirmed_succeeded' }, '人工核对确认远端已成功')}
                      >
                        核对确认已完成
                      </Button>
                      <Button
                        size="small" danger loading={respondingReqId === req.id}
                        onClick={() => void onRespondHuman(req.id, 'reject', { reconciliation: 'escalated' }, '人工升级处理并中止该调用')}
                      >
                        升级人工处理
                      </Button>
                    </Space>
                  ) : null}
                </>
              ) : req.request_type === 'missing_input' && onRespondHuman ? (
                <Space.Compact className="atp-full-width">
                  <Input
                    size="small"
                    aria-label={`回复 ${req.title}`}
                    placeholder="补充业务规则或参数后继续执行…"
                    value={answers[req.id] ?? ''}
                    onChange={(e) => setAnswers((p) => ({ ...p, [req.id]: e.target.value }))}
                  />
                  <Button
                    size="small" type="primary" loading={respondingReqId === req.id}
                    disabled={!(answers[req.id] ?? '').trim()}
                    onClick={() => {
                      const val = (answers[req.id] ?? '').trim();
                      void onRespondHuman(req.id, 'submit', { rule: val, answer: val }, val);
                    }}
                  >
                    提交并继续
                  </Button>
                </Space.Compact>
              ) : req.request_type === 'artifact_review' && onOpenWorkspaceTab ? (
                <Button
                  size="small" type="primary" icon={<FileSearchOutlined />}
                  onClick={() => onOpenWorkspaceTab('artifacts', req.artifact_id ?? undefined)}
                >
                  审阅产物草稿
                </Button>
              ) : onRespondHuman ? (
                <Space size={8}>
                  <Button
                    size="small" type="primary" icon={<CheckCircleOutlined />} loading={respondingReqId === req.id}
                    onClick={() => void onRespondHuman(req.id, 'approve', undefined, '工作台批准')}
                  >
                    批准执行
                  </Button>
                  <Button
                    size="small" danger icon={<CloseCircleOutlined />} loading={respondingReqId === req.id}
                    onClick={() => void onRespondHuman(req.id, 'reject', undefined, '工作台拒绝')}
                  >
                    拒绝
                  </Button>
                </Space>
              ) : null}
            </Space>
          </Card>
        );
      })}
    </>
  );
}
