/**
 * 模型新建与安全编辑弹窗（不提交废弃计费字段，编辑时留空密钥保留现有加密凭据）。
 */
import { Col, Form, Input, InputNumber, Modal, Row, Select, Space, Switch, Tag } from 'antd';
import { useEffect } from 'react';
import { CHAT_ROUTING_TAG_OPTIONS, type ModelConfigCreatePayload, type ModelConfigUpdatePayload } from '../api/adminAiApi';
import type { ModelConfigOut } from '@/shared/api/types';

interface ModelFormValues {
  name: string;
  provider: 'openai_compatible' | 'anthropic' | 'domestic' | 'tei' | 'test_double';
  model_kind: 'chat' | 'embedding' | 'rerank';
  routing_tags: string[];
  model_id: string;
  base_url: string;
  api_key: string;
  supports_streaming: boolean;
  supports_tool_calling: boolean;
  supports_structured_output: boolean;
  context_window: number;
  max_output_tokens: number;
  timeout_seconds: number;
  max_retries: number;
  fallback_model_id?: number | null;
  is_default: boolean;
}

const PROVIDER_OPTIONS = [
  { value: 'openai_compatible', label: 'OpenAI 兼容 (OpenAI/DeepSeek/vLLM)' },
  { value: 'tei', label: 'Hugging Face TEI (/embed, /rerank)' },
  { value: 'anthropic', label: 'Anthropic Claude' },
  { value: 'domestic', label: '国产大模型' },
  { value: 'test_double', label: '受控测试桩模型' },
];

const KIND_OPTIONS = [
  { value: 'chat', label: '对话 / 推理 / 编码 / 复审 (chat)' },
  { value: 'embedding', label: '向量化 (embedding)' },
  { value: 'rerank', label: '重排 (rerank)' },
];

export function ModelEditorModal({
  open,
  editingModel,
  models,
  loading,
  onCancel,
  onCreate,
  onUpdate,
}: {
  open: boolean;
  editingModel: ModelConfigOut | null;
  models: ModelConfigOut[];
  loading: boolean;
  onCancel: () => void;
  onCreate: (payload: ModelConfigCreatePayload) => void;
  onUpdate: (modelId: number, payload: ModelConfigUpdatePayload) => void;
}) {
  const [form] = Form.useForm<ModelFormValues>();
  const selectedKind = Form.useWatch('model_kind', form) ?? 'chat';
  const selectedProvider = Form.useWatch('provider', form) ?? 'openai_compatible';
  const isEdit = Boolean(editingModel);

  useEffect(() => {
    if (!open) return;
    if (editingModel) {
      form.setFieldsValue({
        name: editingModel.name,
        provider: editingModel.provider as ModelFormValues['provider'],
        model_kind: editingModel.model_kind as ModelFormValues['model_kind'],
        routing_tags: editingModel.routing_tags ?? [],
        model_id: editingModel.model_id,
        base_url: editingModel.base_url,
        api_key: '',
        supports_streaming: editingModel.supports_streaming,
        supports_tool_calling: editingModel.supports_tool_calling,
        supports_structured_output: editingModel.supports_structured_output,
        context_window: editingModel.context_window,
        max_output_tokens: editingModel.max_output_tokens,
        timeout_seconds: editingModel.timeout_seconds,
        max_retries: editingModel.max_retries,
        fallback_model_id: editingModel.fallback_model_id ?? undefined,
        is_default: editingModel.is_default,
      });
    } else {
      form.resetFields();
      form.setFieldsValue({
        provider: 'openai_compatible',
        model_kind: 'chat',
        routing_tags: [],
        base_url: 'https://api.openai.com/v1',
        api_key: '',
        supports_streaming: true,
        supports_tool_calling: true,
        supports_structured_output: true,
        context_window: 32768,
        max_output_tokens: 4096,
        timeout_seconds: 60,
        max_retries: 2,
        is_default: false,
      });
    }
  }, [open, editingModel, form]);

  const fallbackOptions = models
    .filter((m) => m.id !== editingModel?.id && m.model_kind === selectedKind && m.is_active)
    .map((m) => ({ value: m.id, label: `${m.name} (${m.model_id})` }));

  const handleFinish = (v: ModelFormValues) => {
    const isChat = v.model_kind === 'chat';
    if (!editingModel) {
      onCreate({
        name: v.name.trim(), provider: v.provider, model_kind: v.model_kind,
        routing_tags: isChat ? (v.routing_tags ?? []) : [], model_id: v.model_id.trim(),
        base_url: v.base_url.trim(), api_key: v.api_key ?? '',
        supports_streaming: isChat ? v.supports_streaming : false,
        supports_tool_calling: isChat ? v.supports_tool_calling : false,
        supports_structured_output: isChat ? v.supports_structured_output : false,
        context_window: v.context_window, max_output_tokens: v.max_output_tokens,
        temperature: 0.2, top_p: 1, max_tokens: v.max_output_tokens,
        timeout_seconds: v.timeout_seconds, max_retries: v.max_retries,
        fallback_model_id: v.fallback_model_id ?? null, is_default: Boolean(v.is_default), is_active: true,
      });
      return;
    }

    const patch: ModelConfigUpdatePayload = {
      name: v.name.trim(), model_kind: v.model_kind,
      routing_tags: isChat ? (v.routing_tags ?? []) : [], model_id: v.model_id.trim(),
      base_url: v.base_url.trim(), clear_api_key: false,
      supports_streaming: isChat ? v.supports_streaming : false,
      supports_tool_calling: isChat ? v.supports_tool_calling : false,
      supports_structured_output: isChat ? v.supports_structured_output : false,
      context_window: v.context_window, max_output_tokens: v.max_output_tokens, max_tokens: v.max_output_tokens,
      timeout_seconds: v.timeout_seconds, max_retries: v.max_retries,
      fallback_model_id: v.fallback_model_id ?? null, is_default: Boolean(v.is_default),
    };
    if (v.api_key && v.api_key.trim()) {
      patch.api_key = v.api_key.trim();
    }
    onUpdate(editingModel.id, patch);
  };

  return (
    <Modal
      title={editingModel ? `编辑模型配置 · ${editingModel.name}` : '新增模型配置'}
      open={open}
      width={680}
      onCancel={onCancel}
      onOk={() => form.submit()}
      confirmLoading={loading}
      destroyOnHidden
    >
      <Form form={form} layout="vertical" size="small" onFinish={handleFinish}>
        <Row gutter={12}>
          <Col span={12}>
            <Form.Item name="name" label="配置名称" rules={[{ required: true, message: '请输入名称' }]}>
              <Input placeholder="例如：生产主模型 DeepSeek-V3 / BGE-M3" />
            </Form.Item>
          </Col>
          <Col span={12}>
            <Form.Item name="provider" label="协议 / 提供商">
              <Select disabled={isEdit} options={PROVIDER_OPTIONS} />
            </Form.Item>
          </Col>
        </Row>
        <Row gutter={12}>
          <Col span={12}>
            <Form.Item name="model_kind" label="模型类型">
              <Select onChange={(kind) => { if (kind !== 'chat') form.setFieldValue('routing_tags', []); }} options={KIND_OPTIONS} />
            </Form.Item>
          </Col>
          <Col span={12}>
            <Form.Item name="model_id" label="模型标识 (Model ID)" rules={[{ required: true, message: '请输入模型 ID' }]}>
              <Input placeholder="例如：gpt-4o / BAAI/bge-m3" />
            </Form.Item>
          </Col>
        </Row>
        <Form.Item name="base_url" label="API Base URL">
          <Input placeholder="https://api.openai.com/v1" />
        </Form.Item>
        {selectedKind === 'chat' ? (
          <Form.Item name="routing_tags" label="角色路由标签">
            <Select mode="multiple" placeholder="选择该模型承担的 Agent 角色" options={[...CHAT_ROUTING_TAG_OPTIONS]} />
          </Form.Item>
        ) : null}
        <Form.Item
          name="api_key"
          label={
            <Space size={8}>
              <span>API Key（写后加密存储，绝不回显明文）</span>
              {editingModel ? (
                <Tag color={editingModel.has_api_key ? 'green' : 'orange'}>
                  {editingModel.has_api_key ? `已配置：${editingModel.api_key_masked || editingModel.masked_api_key}` : '未配置密钥'}
                </Tag>
              ) : null}
            </Space>
          }
          rules={isEdit || selectedProvider === 'test_double' ? [] : [{ required: true, message: '请输入 API Key' }]}
          extra={isEdit ? '留空将保留当前已加密存储的密钥；如需单独轮换密钥，也可使用列表页「轮换密钥」操作。' : undefined}
        >
          <Input.Password placeholder={isEdit ? '留空则保留现有密钥' : '输入 API Key'} autoComplete="new-password" />
        </Form.Item>
        <Row gutter={12}>
          <Col span={6}><Form.Item name="context_window" label="上下文窗口"><InputNumber min={1024} max={2000000} className="atp-full-width" /></Form.Item></Col>
          <Col span={6}><Form.Item name="max_output_tokens" label="最大输出"><InputNumber min={128} max={200000} className="atp-full-width" /></Form.Item></Col>
          <Col span={6}><Form.Item name="timeout_seconds" label="超时 (秒)"><InputNumber min={5} max={600} className="atp-full-width" /></Form.Item></Col>
          <Col span={6}><Form.Item name="max_retries" label="最大重试"><InputNumber min={0} max={5} className="atp-full-width" /></Form.Item></Col>
        </Row>
        <Row gutter={12}>
          <Col span={12}>
            <Form.Item name="fallback_model_id" label="降级备选模型">
              <Select allowClear placeholder="可选：主模型失败时自动降级" options={fallbackOptions} />
            </Form.Item>
          </Col>
          <Col span={12}>
            <Space size={16} style={{ marginTop: 22 }}>
              <Form.Item name="is_default" label="组织默认" valuePropName="checked" style={{ marginBottom: 0 }}><Switch size="small" /></Form.Item>
              {selectedKind === 'chat' ? (
                <>
                  <Form.Item name="supports_streaming" label="流式" valuePropName="checked" style={{ marginBottom: 0 }}><Switch size="small" /></Form.Item>
                  <Form.Item name="supports_tool_calling" label="工具调用" valuePropName="checked" style={{ marginBottom: 0 }}><Switch size="small" /></Form.Item>
                  <Form.Item name="supports_structured_output" label="结构化" valuePropName="checked" style={{ marginBottom: 0 }}><Switch size="small" /></Form.Item>
                </>
              ) : null}
            </Space>
          </Col>
        </Row>
      </Form>
    </Modal>
  );
}
