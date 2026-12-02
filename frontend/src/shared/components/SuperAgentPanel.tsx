/**
 * 全工作区共享右侧 SuperAgent 协作面板：
 * - 直连 superagentApi.createTask，透传完整 PageContext 作为 page_context（服务端二次鉴权）；
 * - 支持查看并管理授权上下文引用、切换 execute / plan_first / direct 调度模式；
 * - direct 模式在面板内即时展示 Supervisor 回复并支持跳转完整工作台，复杂模式直达任务协作页。
 */
import {
  CloseOutlined,
  FullscreenExitOutlined,
  FullscreenOutlined,
  RobotOutlined,
  SendOutlined,
} from '@ant-design/icons';
import { Alert, App, Button, Card, Input, Select, Space, Tag, Typography } from 'antd';
import { useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { superagentApi, type SupervisorDirectReply, type TaskMode } from '@/domains/agent-workbench/api/superagentApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { MarkdownViewer } from '@/shared/components/MarkdownViewer';
import { usePageContext } from '@/shared/context/PageContext';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

const QUICK_PROMPTS: Record<string, string[]> = {
  test_case: ['分析当前选中用例的覆盖缺口', '补充幂等、权限与异常边界场景', '检查重复用例并提出纠偏建议'],
  api_definition: ['生成契约、边界、权限与幂等用例草稿', '分析接口参数校验与异常响应', '生成接口自动化脚本草稿'],
  script: ['审查当前脚本断言完整性并提出差异建议', '补充边界异常测试函数草稿'],
  knowledge_base: ['基于授权知识库生成业务测试计划', '梳理核心业务规则并保留切片引用'],
  default: ['分析当前页面资产并识别测试覆盖缺口', '规划并发分析与验证任务'],
};

export function SuperAgentPanel() {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const { projectId, currentProject } = useWorkspace();
  const {
    context,
    panelOpen,
    panelMaximized,
    setPanelOpen,
    setPanelMaximized,
    setActiveTaskId,
    removeExtraRef,
    clearExtraRefs,
  } = usePageContext();
  const [mode, setMode] = useState<TaskMode>('auto');
  const [prompt, setPrompt] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [quickResult, setQuickResult] = useState<{ taskId: number; reply: SupervisorDirectReply } | null>(null);

  if (!panelOpen || pathname.startsWith('/workspace/ai/workbench')) return null;

  const suggestions = QUICK_PROMPTS[context.resource_type ?? 'default'] ?? QUICK_PROMPTS.default;
  const selectedCount = context.selected_resource_ids.length;
  const focusedCount = context.resource_ids.length;

  async function dispatchPrompt(text: string) {
    const trimmed = text.trim();
    if (!trimmed || !projectId) return;
    setSubmitting(true);
    try {
      const res = await superagentApi.createTask(projectId, {
        title: trimmed.slice(0, 64),
        goal: trimmed,
        mode,
        page_context: { ...context },
      });
      setPrompt('');
      setActiveTaskId(res.task.id);
      if ((mode === 'direct' || mode === 'auto') && res.supervisor_reply && !res.plan) {
        setQuickResult({ taskId: res.task.id, reply: res.supervisor_reply });
        message.success(`Supervisor 已完成直聊回复（任务 #${res.task.id}）`);
        return;
      }
      setQuickResult(null);
      message.success(`已创建协作任务 #${res.task.id} 并携带当前页面上下文进入工作台`);
      navigate(`/workspace/ai/workbench/${res.task.id}`);
    } catch (cause) {
      message.error(getErrorMessage(cause));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <aside
      className="atp-assistant-dock"
      data-maximized={panelMaximized}
      aria-label="SuperAgent 协作助手"
    >
      <div className="atp-assistant-header">
        <Space size={6}>
          <RobotOutlined style={{ color: 'var(--atp-brand)' }} />
          <Typography.Text strong>SuperAgent</Typography.Text>
          <Tag color="cyan" style={{ margin: 0 }}>当前页上下文</Tag>
        </Space>
        <Space size={2}>
          <Button
            size="small" type="text"
            aria-label={panelMaximized ? '还原助手面板宽度' : '放大助手面板'}
            icon={panelMaximized ? <FullscreenExitOutlined /> : <FullscreenOutlined />}
            onClick={() => setPanelMaximized(!panelMaximized)}
          />
          <Button
            size="small" type="text" aria-label="收起 SuperAgent 面板"
            icon={<CloseOutlined />} onClick={() => setPanelOpen(false)}
          />
        </Space>
      </div>

      <div className="atp-assistant-body">
        <div className="atp-context-box">
          <Space direction="vertical" size={4} className="atp-full-width">
            <Space style={{ justifyContent: 'space-between', width: '100%' }}>
              <Typography.Text strong style={{ fontSize: 12 }}>当前页面上下文 · 服务端复核权限</Typography.Text>
              {context.resource_revision ? <Tag style={{ margin: 0 }}>v{context.resource_revision}</Tag> : null}
            </Space>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              项目：{currentProject?.name ?? '未选择'} · 路由：{context.route}
            </Typography.Text>
            <Space wrap size={4}>
              {context.resource_type ? <Tag color="teal">{context.resource_type}</Tag> : null}
              {selectedCount > 0 ? <Tag color="processing">已选中 {selectedCount} 项</Tag> : null}
              {focusedCount > 0 ? <Tag>当前聚焦 {focusedCount} 项</Tag> : null}
              {context.context_reference ? <Tag>{context.context_reference}</Tag> : null}
            </Space>
            {context.summary ? <Typography.Text type="secondary" style={{ fontSize: 12 }}>{context.summary}</Typography.Text> : null}
            {context.extra_refs.length > 0 ? (
              <Space wrap size={4}>
                {context.extra_refs.map((ref) => (
                  <Tag key={ref.key} closable onClose={() => removeExtraRef(ref.key)}>{ref.label}</Tag>
                ))}
                <Button size="small" type="link" onClick={clearExtraRefs}>清空附加引用</Button>
              </Space>
            ) : null}
          </Space>
        </div>

        <Alert
          type="info" showIcon
          message="AI 产出默认生成结构化草稿，经独立 Reviewer 复审与人工确认后才写入正式业务数据。"
        />

        {quickResult ? (
          <Card
            size="small"
            title={`Supervisor 快速回复 · 任务 #${quickResult.taskId}`}
            extra={(
              <Button size="small" type="link" onClick={() => navigate(`/workspace/ai/workbench/${quickResult.taskId}`)}>
                进入工作台
              </Button>
            )}
          >
            <MarkdownViewer content={quickResult.reply.reply} />
          </Card>
        ) : null}

        <div>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>快捷协作指令</Typography.Text>
          <Space wrap size={6} style={{ marginTop: 6 }}>
            {suggestions.map((item) => (
              <Button key={item} size="small" onClick={() => setPrompt(item)}>{item}</Button>
            ))}
          </Space>
        </div>
      </div>

      <div className="atp-assistant-footer">
        <Space direction="vertical" size={8} className="atp-full-width">
          <Space style={{ justifyContent: 'space-between', width: '100%' }}>
            <Select
              size="small" aria-label="协作调度模式" value={mode} style={{ width: 142 }} onChange={setMode}
              options={[
                { value: 'auto', label: '自动路由' },
                { value: 'execute', label: '直接执行' },
                { value: 'plan_first', label: '先规划后确认' },
                { value: 'direct', label: '快速直接问答' },
              ]}
            />
            <Button size="small" type="link" onClick={() => navigate('/workspace/ai/workbench')}>
              打开完整工作台
            </Button>
          </Space>
          <Input.TextArea
            aria-label="向 SuperAgent 下达当前页任务"
            placeholder="补充任务要求，或基于当前选中资源发起分析与草稿生成…"
            autoSize={{ minRows: 2, maxRows: 4 }}
            value={prompt}
            onChange={(e) => setPrompt(e.target.value)}
            onPressEnter={(e) => {
              if (!e.shiftKey) {
                e.preventDefault();
                void dispatchPrompt(prompt);
              }
            }}
          />
          <Button
            type="primary" block icon={<SendOutlined />} loading={submitting}
            disabled={!projectId || !prompt.trim()} onClick={() => void dispatchPrompt(prompt)}
          >
            发送给 SuperAgent
          </Button>
        </Space>
      </div>
    </aside>
  );
}
