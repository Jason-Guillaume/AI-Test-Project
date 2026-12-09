/**
 * SuperAgent 三入口统一对话输入器：
 * - 单主输入框，默认自动路由（Auto），Enter 发送 / Shift+Enter 换行 / 严防中文输入法合成期误提交；
 * - 支持可移除上下文芯片、渐进式高级设置披露、停止本轮回复（不取消后台任务）、出错保留草稿与重试；
 * - 未配置可用模型时给出明确修复入口引导。
 */
import { ReloadOutlined, SendOutlined, StopOutlined } from '@ant-design/icons';
import { Alert, Button, Input, Space, Tag, Tooltip } from 'antd';
import { useRef } from 'react';
import { useNavigate } from 'react-router-dom';
import type { TaskMode } from '../api/superagentTypes';
import type { ConversationTurnPhase } from '../hooks/useConversationSession';
import { ContextPickerPopover } from './ContextPickerPopover';
import { ConversationSettingsPopover, type ComposerAdvancedSettings } from './ConversationSettingsPopover';
import { useAuth } from '@/shared/auth/AuthContext';
import type { ContextReferenceItem } from '@/shared/context/PageContext';

const MODE_LABELS: Record<TaskMode, string> = {
  auto: '自动',
  direct: '仅问答',
  plan_first: '先规划',
  execute: '直接执行',
};

const PHASE_META: Partial<Record<ConversationTurnPhase, { color: string; label: string }>> = {
  accepted: { color: 'processing', label: '已受理，等待响应…' },
  running: { color: 'processing', label: '正在回复…' },
  reconnecting: { color: 'warning', label: '连接中断，正在核对本轮状态…' },
};

function formatFriendlyError(error: { code: string; message: string }): string {
  switch (error.code) {
    case 'CONVERSATION_TURN_IN_PROGRESS':
      return '当前对话已有另一轮回复正在执行，请稍候完成后再发送，或刷新同步最新进度。';
    case 'IDEMPOTENCY_CONFLICT':
      return '检测到重复提交的内容冲突，已自动拦截，请确认草稿后重新发送。';
    case 'TURN_LEASE_EXPIRED_RECONCILED':
      return '后端执行进程曾异常中断，已自动收敛本轮状态。请核对已产生的结果后再决定是否重新发起，避免重复执行外部副作用工具。';
    case 'CONVERSATION_TURN_STALE':
      return '本轮执行租约已过期，请刷新会话核对当前状态后再重试。';
    default:
      return error.message;
  }
}

interface ConversationComposerProps {
  projectId: number;
  organizationId?: number | null;
  value: string;
  onChange: (next: string) => void;
  settings: ComposerAdvancedSettings;
  onSettingsChange: (next: ComposerAdvancedSettings) => void;
  extraRefs: ContextReferenceItem[];
  onAttachRef: (item: ContextReferenceItem) => void;
  onRemoveRef: (key: string) => void;
  streaming: boolean;
  turnPhase?: ConversationTurnPhase;
  hasActiveChatModel?: boolean;
  lastError?: { code: string; message: string } | null;
  onSend: () => unknown;
  onCancelReply: () => void;
  onRetry?: () => unknown;
  placeholder?: string;
  compact?: boolean;
  ariaLabel?: string;
}

export function ConversationComposer({
  projectId, organizationId, value, onChange, settings, onSettingsChange,
  extraRefs, onAttachRef, onRemoveRef, streaming, turnPhase = 'idle', hasActiveChatModel = true,
  lastError, onSend, onCancelReply, onRetry, placeholder, compact = false, ariaLabel,
}: ConversationComposerProps) {
  const navigate = useNavigate();
  const { user } = useAuth();
  const composingRef = useRef(false);

  const missingModel = !hasActiveChatModel || lastError?.code === 'ROLE_MODEL_REQUIRED';
  const phaseTag = PHASE_META[turnPhase];

  function handleKeyDown(event: React.KeyboardEvent<HTMLTextAreaElement>) {
    const nativeComposing = (event.nativeEvent as KeyboardEvent).isComposing;
    if (event.key === 'Enter' && !event.shiftKey && !composingRef.current && !nativeComposing) {
      event.preventDefault();
      if (!streaming && value.trim()) void onSend();
    }
  }

  return (
    <div className="atp-composer-shell" data-compact={compact}>
      {missingModel ? (
        <Alert
          type="warning"
          showIcon
          style={{ marginBottom: 8 }}
          message="尚未配置可用的对话模型"
          description={user?.is_admin
            ? '请在系统管理后台的模型中心启用至少一个支持结构化输出的对话模型后重试。'
            : '请联系平台管理员在模型中心启用至少一个可用对话模型。'}
          action={user?.is_admin ? (
            <Button size="small" type="primary" onClick={() => navigate('/admin/models')}>
              前往配置模型
            </Button>
          ) : undefined}
        />
      ) : null}

      {lastError && !missingModel ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 8 }}
          message={formatFriendlyError(lastError)}
          action={onRetry ? (
            <Button size="small" icon={<ReloadOutlined />} onClick={() => void onRetry()}>
              重试
            </Button>
          ) : undefined}
        />
      ) : null}

      {extraRefs.length > 0 ? (
        <div className="atp-composer-chips">
          {extraRefs.map((ref) => (
            <Tag key={ref.key} closable onClose={() => onRemoveRef(ref.key)}>
              {ref.label}
            </Tag>
          ))}
        </div>
      ) : null}

      <Input.TextArea
        aria-label={ariaLabel ?? '向 SuperAgent 提问或描述测试任务'}
        variant="borderless"
        className="atp-composer-textarea"
        placeholder={placeholder ?? '输入关于当前项目的任何问题，或描述你想完成的测试任务…'}
        autoSize={{ minRows: compact ? 2 : 3, maxRows: compact ? 5 : 8 }}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onCompositionStart={() => { composingRef.current = true; }}
        onCompositionEnd={() => { composingRef.current = false; }}
        onKeyDown={handleKeyDown}
      />

      <div className="atp-composer-toolbar">
        <Space size={6} wrap>
          <ContextPickerPopover
            projectId={projectId}
            selectedRefs={extraRefs}
            onAttach={onAttachRef}
            onRemoveRef={onRemoveRef}
            knowledgeRetrieval={settings.knowledgeRetrieval ?? 'auto'}
            knowledgeScopeIds={settings.knowledgeScopeIds ?? []}
            onKnowledgeChange={(mode, scopeIds) =>
              onSettingsChange({ ...settings, knowledgeRetrieval: mode, knowledgeScopeIds: scopeIds })
            }
          />
          <Tooltip title="默认自动判断直接回答、补充澄清还是启动并行协作；可在右侧「设置」中切换">
            <Tag color="cyan" style={{ margin: 0, cursor: 'default' }}>
              {MODE_LABELS[settings.mode]}
            </Tag>
          </Tooltip>
          {phaseTag ? (
            <Tag color={phaseTag.color} style={{ margin: 0 }}>
              {phaseTag.label}
            </Tag>
          ) : null}
        </Space>

        <Space size={6}>
          <ConversationSettingsPopover
            projectId={projectId}
            organizationId={organizationId}
            value={settings}
            onChange={onSettingsChange}
            compact={compact}
          />
          {streaming ? (
            <Tooltip title="仅停止当前回复流，不会取消后台运行中的协作任务">
              <Button size="small" danger icon={<StopOutlined />} onClick={onCancelReply}>
                停止回复
              </Button>
            </Tooltip>
          ) : (
            <Button
              type="primary"
              size="small"
              icon={<SendOutlined />}
              disabled={!value.trim()}
              onClick={() => void onSend()}
            >
              发送
            </Button>
          )}
        </Space>
      </div>
    </div>
  );
}
