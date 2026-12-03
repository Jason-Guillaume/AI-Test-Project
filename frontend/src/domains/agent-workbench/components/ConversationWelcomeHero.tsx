/**
 * 对话优先首页欢迎屏组件（当对话尚无消息时展示）：
 * 极简标题 + 共享主输入框 + 4 个任务起步卡 + 项目上下文提示。
 */
import { Typography } from 'antd';
import type { ConversationTurnPhase } from '../hooks/useConversationSession';
import { ConversationComposer } from './ConversationComposer';
import type { ComposerAdvancedSettings } from './ConversationSettingsPopover';
import type { ContextReferenceItem } from '@/shared/context/PageContext';

const STARTER_TASKS = [
  { title: '检查接口覆盖', desc: '梳理接口契约、参数边界与权限覆盖缺口', prompt: '分析当前项目核心接口的契约完整性、边界值、权限校验与幂等覆盖缺口。' },
  { title: '生成测试用例', desc: '基于需求、接口与知识库生成结构化用例草稿', prompt: '根据当前项目接口、需求、知识库与历史用例，补齐权限、幂等、异常与边界测试用例草稿。' },
  { title: '分析失败运行', desc: '结合最近执行日志与测试结果定位失败根因', prompt: '结合近期失败测试运行记录与日志，完成失败聚类分析并输出缺陷草稿。' },
  { title: '编写自动化脚本', desc: '编写并审查接口/UI 自动化脚本草稿', prompt: '针对当前项目核心接口编写 pytest 自动化测试脚本草稿，补充清晰状态码与业务字段断言。' },
];

interface ConversationWelcomeHeroProps {
  projectId: number;
  projectName: string;
  organizationId: number;
  value: string;
  onChange: (next: string) => void;
  settings: ComposerAdvancedSettings;
  onSettingsChange: (next: ComposerAdvancedSettings) => void;
  extraRefs: ContextReferenceItem[];
  onAttachRef: (item: ContextReferenceItem) => void;
  onRemoveRef: (key: string) => void;
  streaming: boolean;
  turnPhase?: ConversationTurnPhase;
  hasActiveChatModel: boolean;
  lastError: { code: string; message: string } | null;
  onSend: () => unknown;
  onCancelReply: () => void;
  onRetry: () => unknown;
  onApplyStarter: (prompt: string) => void;
}

export function ConversationWelcomeHero({
  projectId, projectName, organizationId, value, onChange, settings, onSettingsChange,
  extraRefs, onAttachRef, onRemoveRef, streaming, turnPhase, hasActiveChatModel, lastError,
  onSend, onCancelReply, onRetry, onApplyStarter,
}: ConversationWelcomeHeroProps) {
  return (
    <div className="atp-chat-home-hero">
      <div className="atp-chat-home-inner">
        <Typography.Title level={2} className="atp-chat-home-title">
          今天想测试什么？
        </Typography.Title>
        <Typography.Paragraph type="secondary" className="atp-chat-home-subtitle">
          直接提问或描述测试目标，SuperAgent 会自动选择直接回答还是启动并行协作。
        </Typography.Paragraph>

        <ConversationComposer
          projectId={projectId}
          organizationId={organizationId}
          value={value}
          onChange={onChange}
          settings={settings}
          onSettingsChange={onSettingsChange}
          extraRefs={extraRefs}
          onAttachRef={onAttachRef}
          onRemoveRef={onRemoveRef}
          streaming={streaming}
          turnPhase={turnPhase}
          hasActiveChatModel={hasActiveChatModel}
          lastError={lastError}
          onSend={onSend}
          onCancelReply={onCancelReply}
          onRetry={onRetry}
        />

        <div className="atp-starter-section">
          <Typography.Text type="secondary" strong style={{ fontSize: 12.5 }}>
            试试这些任务
          </Typography.Text>
          <div className="atp-starter-grid">
            {STARTER_TASKS.map((tpl) => (
              <button
                key={tpl.title}
                type="button"
                className="atp-starter-card"
                onClick={() => onApplyStarter(tpl.prompt)}
              >
                <strong>{tpl.title}</strong>
                <span>{tpl.desc}</span>
              </button>
            ))}
          </div>
        </div>

        <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
          当前项目「{projectName}」已自动就绪，需要聚焦具体接口、用例或知识库时点击「+ 上下文」。
        </Typography.Text>
      </div>
    </div>
  );
}
