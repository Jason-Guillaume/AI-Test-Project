/**
 * AI 工作台发起首页（/workspace/ai/new）：
 * 支持直聊/自动执行/先规划三种模式、快捷模板、资源上下文引用与高级运行策略展开。
 */
import { RobotOutlined, SendOutlined, SettingOutlined } from '@ant-design/icons';
import { App, Button, Card, Col, Collapse, Input, InputNumber, Row, Segmented, Space, Tag, Typography } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { agentWorkbenchApi } from '../api/agentWorkbenchApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { PageHeader } from '@/shared/components/PageHeader';
import { ProjectRequiredState } from '@/shared/components/StateViews';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

const TEMPLATES = [
  { title: '生成测试用例', desc: '基于需求、接口、知识库与历史资产生成幂等/权限/边界用例草稿', prompt: '根据当前项目接口、需求、知识库与历史用例，补齐权限、幂等、异常与边界测试用例草稿。' },
  { title: '接口覆盖分析', desc: '识别接口契约、参数校验、权限与状态流转缺口', prompt: '分析当前项目核心接口的契约完整性、边界值、权限校验与幂等覆盖缺口。' },
  { title: '自动化脚本开发', desc: '编写并调试接口/UI 自动化脚本，生成差异供人工审查入库', prompt: '针对当前项目核心接口编写 pytest 自动化测试脚本草稿，补充清晰状态码与业务字段断言。' },
  { title: '缺陷根因分析', desc: '结合真实执行日志、测试结果与知识库定位失败原因', prompt: '结合近期失败测试运行记录与日志，完成失败聚类分析并输出缺陷草稿。' },
];

export function TaskComposerPage() {
  const { projectId, currentProject } = useWorkspace();
  if (!projectId || !currentProject) return <ProjectRequiredState />;
  return <TaskComposerBody projectId={projectId} projectName={currentProject.name} />;
}

function TaskComposerBody({ projectId, projectName }: { projectId: number; projectName: string }) {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const [goal, setGoal] = useState('');
  const [mode, setMode] = useState<'execute' | 'plan_first' | 'direct'>('execute');
  const [maxConcurrency, setMaxConcurrency] = useState(3);
  const [tokenBudget, setTokenBudget] = useState(120000);
  const [submitting, setSubmitting] = useState(false);

  async function handleSubmit() {
    const trimmed = goal.trim();
    if (!trimmed) return;
    setSubmitting(true);
    try {
      const session = await agentWorkbenchApi.createSession(projectId, { title: trimmed.slice(0, 60) });
      navigate(
        `/workspace/ai/workbench?sessionId=${session.id}&mode=${mode}&concurrency=${maxConcurrency}&budget=${tokenBudget}&prompt=${encodeURIComponent(trimmed)}`,
      );
    } catch (cause) {
      message.error(getErrorMessage(cause));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="AI 工作台"
        subtitle={`当前项目：${projectName} · 与 Supervisor 持续协作，由专业 Worker 并发分析、执行与复审`}
        extra={(
          <Space>
            <Button onClick={() => navigate('/workspace/ai/tasks')}>我的任务</Button>
            <Button onClick={() => navigate('/workspace/ai/inbox')}>待处理事项</Button>
          </Space>
        )}
      />
      <Card style={{ maxWidth: 920, width: '100%', marginInline: 'auto' }}>
        <Space direction="vertical" size={16} className="atp-full-width">
          <Space align="center" size={10}>
            <span className="atp-brand-icon"><RobotOutlined /></span>
            <div>
              <Typography.Title level={4} style={{ margin: 0 }}>今天需要完成什么测试任务？</Typography.Title>
              <Typography.Text type="secondary">支持自动意图路由：简单问题秒级直答，复杂任务自动规划并发 Worker。</Typography.Text>
            </div>
          </Space>

          <Segmented
            value={mode}
            onChange={(val) => setMode(val as 'execute' | 'plan_first' | 'direct')}
            options={[
              { label: '自动调度执行', value: 'execute' },
              { label: '先规划后确认', value: 'plan_first' },
              { label: '快速直接对话', value: 'direct' },
            ]}
          />

          <Input.TextArea
            aria-label="任务目标"
            placeholder="例如：根据订单接口和历史用例，补齐权限、幂等和异常场景…"
            autoSize={{ minRows: 4, maxRows: 8 }}
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
          />

          <Space style={{ justifyContent: 'space-between', width: '100%' }} wrap>
            <Space wrap>
              <Tag color="cyan">当前项目：{projectName}</Tag>
              <Tag>Supervisor：快速模型</Tag>
              <Tag>并发上限：{maxConcurrency}</Tag>
            </Space>
            <Button
              type="primary"
              icon={<SendOutlined />}
              loading={submitting}
              disabled={!goal.trim()}
              onClick={() => void handleSubmit()}
            >
              发起任务
            </Button>
          </Space>

          <Collapse
            ghost
            size="small"
            items={[{
              key: 'advanced',
              label: <Space size={4}><SettingOutlined /><span>高级策略（并发上限、Token 预算与复审规则）</span></Space>,
              children: (
                <Space wrap size={16}>
                  <Space size={6}>
                    <Typography.Text type="secondary">并发上限</Typography.Text>
                    <InputNumber min={1} max={8} value={maxConcurrency} onChange={(v) => setMaxConcurrency(v ?? 3)} />
                  </Space>
                  <Space size={6}>
                    <Typography.Text type="secondary">Token 预算</Typography.Text>
                    <InputNumber min={8000} max={500000} step={8000} value={tokenBudget} onChange={(v) => setTokenBudget(v ?? 120000)} />
                  </Space>
                </Space>
              ),
            }]}
          />

          <Row gutter={[12, 12]}>
            {TEMPLATES.map((tpl) => (
              <Col xs={24} md={12} key={tpl.title}>
                <Card
                  size="small"
                  hoverable
                  onClick={() => setGoal(tpl.prompt)}
                  title={tpl.title}
                >
                  <Typography.Text type="secondary">{tpl.desc}</Typography.Text>
                </Card>
              </Col>
            ))}
          </Row>
        </Space>
      </Card>
    </div>
  );
}
