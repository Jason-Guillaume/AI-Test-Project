/**
 * 知识库模型绑定卡片：Embedding、Rerank 与独立 Summary（chat）模型绑定、在线探针与自动摘要开关。
 */
import { ApiOutlined } from '@ant-design/icons';
import { Button, Card, Divider, Form, type FormInstance, Select, Space, Switch, Typography } from 'antd';
import type {
  KnowledgeBaseHealthOut,
  KnowledgeModelOptionOut,
} from '@/domains/knowledge/api/knowledgeApi';

interface Props {
  form: FormInstance;
  canEdit: boolean;
  health?: KnowledgeBaseHealthOut;
  embModels: KnowledgeModelOptionOut[];
  rrModels: KnowledgeModelOptionOut[];
  chatModels: KnowledgeModelOptionOut[];
  testingModel: boolean;
  onTestModel: (modelId: number) => void;
}

export function KnowledgeModelBindingCard({
  form,
  canEdit,
  health,
  embModels,
  rrModels,
  chatModels,
  testingModel,
  onTestModel,
}: Props) {
  const watchedEmbId = Form.useWatch('embedding_model_id', form);
  const watchedRrId = Form.useWatch('rerank_model_id', form);
  const watchedSummaryId = Form.useWatch('summary_model_id', form);
  const embId = watchedEmbId ?? health?.effective_embedding.model_config_id;
  const rrId = watchedRrId ?? health?.effective_rerank.model_config_id;
  const defaultChatId = chatModels.find((m) => m.is_default)?.id;
  const summaryId = watchedSummaryId ?? defaultChatId;

  return (
    <Card size="small" title="模型绑定（复用组织加密凭据，不重复录入密钥）">
      <Form.Item name="embedding_model_id" label="Embedding 模型（留空则继承组织默认）">
        <Select
          allowClear
          placeholder="继承组织默认 Embedding 模型"
          options={embModels.map((m) => ({
            value: m.id,
            label: `${m.name} (${m.model_id})${m.is_default ? ' [默认]' : ''}`,
          }))}
        />
      </Form.Item>
      <Form.Item name="rerank_model_id" label="Rerank 模型（留空则继承组织默认）">
        <Select
          allowClear
          placeholder="继承组织默认 Rerank 模型"
          options={rrModels.map((m) => ({
            value: m.id,
            label: `${m.name} (${m.model_id})${m.is_default ? ' [默认]' : ''}`,
          }))}
        />
      </Form.Item>
      <Divider style={{ margin: '10px 0' }} />
      <Form.Item
        name="summary_model_id"
        label="知识摘要模型（仅允许 Chat 类型模型，留空则继承组织默认）"
      >
        <Select
          allowClear
          placeholder="继承组织默认 Chat 摘要模型"
          options={chatModels.map((m) => ({
            value: m.id,
            label: `${m.name} (${m.model_id})${m.is_default ? ' [默认]' : ''}`,
          }))}
        />
      </Form.Item>
      <Form.Item
        name="auto_summarize"
        label="文档解析后自动生成摘要（默认关闭，避免隐式 Token 消耗）"
        valuePropName="checked"
      >
        <Switch />
      </Form.Item>
      <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 8 }}>
        关闭自动摘要时，可通过「知识概览 → 批量摘要回填预览」或在阅读右侧按需触发。
      </Typography.Text>
      <Space wrap>
        <Button
          size="small"
          icon={<ApiOutlined />}
          disabled={!canEdit || !embId}
          loading={testingModel}
          onClick={() => { if (embId) onTestModel(Number(embId)); }}
        >
          测试 Embedding
        </Button>
        <Button
          size="small"
          icon={<ApiOutlined />}
          disabled={!canEdit || !rrId}
          loading={testingModel}
          onClick={() => { if (rrId) onTestModel(Number(rrId)); }}
        >
          测试 Rerank
        </Button>
        <Button
          size="small"
          icon={<ApiOutlined />}
          disabled={!canEdit || !summaryId}
          loading={testingModel}
          onClick={() => { if (summaryId) onTestModel(Number(summaryId)); }}
        >
          测试摘要模型
        </Button>
      </Space>
    </Card>
  );
}
