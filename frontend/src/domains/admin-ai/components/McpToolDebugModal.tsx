/**
 * Schema 驱动的受控 MCP 工具调试弹窗（支持参数预览、只读校验模式与人工审批门禁）。
 */
import { BugOutlined, PlayCircleOutlined } from '@ant-design/icons';
import { useMutation } from '@tanstack/react-query';
import { Alert, App, Button, Checkbox, InputNumber, Modal, Space, Table, Tag, Typography } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import { adminAiApi, type McpToolDebugResponse, type McpToolPolicy } from '../api/adminAiApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

export interface McpToolInspectItem {
  name: string;
  description?: string;
  inputSchema?: Record<string, unknown>;
}

interface SchemaPropRow {
  name: string;
  type: string;
  required: boolean;
  description: string;
}

function buildInitialArgs(schema?: Record<string, unknown>): Record<string, unknown> {
  const props = schema?.properties;
  if (!props || typeof props !== 'object') return {};
  const result: Record<string, unknown> = {};
  for (const [key, rawDef] of Object.entries(props as Record<string, unknown>)) {
    const def = rawDef && typeof rawDef === 'object' ? (rawDef as Record<string, unknown>) : {};
    if ('default' in def) {
      result[key] = def.default;
      continue;
    }
    const t = String(def.type ?? 'string');
    if (t === 'number' || t === 'integer') result[key] = 0;
    else if (t === 'boolean') result[key] = false;
    else if (t === 'array') result[key] = [];
    else if (t === 'object') result[key] = {};
    else result[key] = '';
  }
  return result;
}

function extractSchemaRows(schema?: Record<string, unknown>): SchemaPropRow[] {
  const props = schema?.properties;
  if (!props || typeof props !== 'object') return [];
  const reqSet = new Set(Array.isArray(schema?.required) ? schema.required.map(String) : []);
  return Object.entries(props as Record<string, unknown>).map(([name, raw]) => {
    const def = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {};
    return {
      name,
      type: String(def.type ?? 'any'),
      required: reqSet.has(name),
      description: String(def.description ?? ''),
    };
  });
}

export function McpToolDebugModal({
  projectId,
  serverId,
  tool,
  policy,
  onClose,
}: {
  projectId: number;
  serverId: number;
  tool: McpToolInspectItem | null;
  policy?: McpToolPolicy;
  onClose: () => void;
}) {
  const { message } = App.useApp();
  const [argsText, setArgsText] = useState('{}');
  const [validateOnly, setValidateOnly] = useState(true);
  const [confirmSideEffect, setConfirmSideEffect] = useState(false);
  const [approvalId, setApprovalId] = useState<number | null>(null);
  const [debugResp, setDebugResp] = useState<McpToolDebugResponse | null>(null);

  const schemaRows = useMemo(() => extractSchemaRows(tool?.inputSchema), [tool?.inputSchema]);

  useEffect(() => {
    if (tool) {
      setArgsText(safeJsonStringify(buildInitialArgs(tool.inputSchema)));
      setValidateOnly(true);
      setConfirmSideEffect(false);
      setApprovalId(null);
      setDebugResp(null);
    }
  }, [tool]);

  const debugMutation = useMutation({
    mutationFn: async () => {
      const parsed = safeJsonParse<Record<string, unknown>>(argsText || '{}');
      if (!parsed.ok || typeof parsed.data !== 'object' || Array.isArray(parsed.data) || parsed.data === null) {
        throw new Error('调用参数必须是合法的 JSON 对象');
      }
      return adminAiApi.debugMcpTool(projectId, serverId, tool!.name, {
        arguments: parsed.data,
        validate_only: validateOnly,
        confirm_side_effect: confirmSideEffect,
        approval_id: approvalId,
      });
    },
    onSuccess: (res) => {
      setDebugResp(res);
      message.success(res.validated ? '参数与权限策略校验通过' : `MCP 工具 ${res.tool_name} 调试调用完成`);
    },
    onError: (err) => message.error(getErrorMessage(err, 'MCP 工具调试失败')),
  });

  return (
    <Modal
      title={
        <Space>
          <BugOutlined />
          <span>MCP 工具受控调试 · {tool?.name ?? ''}</span>
          {policy?.risk_level ? <Tag color={policy.risk_level === 'read_only' ? 'green' : 'volcano'}>{policy.risk_level}</Tag> : null}
          {policy?.requires_approval ? <Tag color="warning">需审批</Tag> : null}
        </Space>
      }
      open={Boolean(tool)}
      width={780}
      onCancel={onClose}
      footer={
        <Space>
          <Button onClick={onClose}>关闭</Button>
          <Button
            type="primary"
            icon={<PlayCircleOutlined />}
            loading={debugMutation.isPending}
            onClick={() => debugMutation.mutate()}
          >
            {validateOnly ? '仅校验策略与参数' : '执行受控调用'}
          </Button>
        </Space>
      }
      destroyOnHidden
    >
      <Space direction="vertical" className="atp-full-width" size={12}>
        {tool?.description ? <Typography.Text type="secondary">{tool.description}</Typography.Text> : null}
        {schemaRows.length > 0 ? (
          <Table<SchemaPropRow>
            size="small"
            rowKey="name"
            pagination={false}
            dataSource={schemaRows}
            columns={[
              { title: '参数名', dataIndex: 'name', width: 150, render: (v: string) => <Tag>{v}</Tag> },
              { title: '类型', dataIndex: 'type', width: 90 },
              { title: '必填', dataIndex: 'required', width: 70, render: (v: boolean) => (v ? <Tag color="red">必填</Tag> : '可选') },
              { title: '说明', dataIndex: 'description', ellipsis: true },
            ]}
          />
        ) : null}

        <CodeEditor title="调用参数 arguments (JSON)" language="json" height={170} value={argsText} onChange={setArgsText} />

        <Space wrap size={16}>
          <Checkbox checked={validateOnly} onChange={(e) => setValidateOnly(e.target.checked)}>
            仅校验 Schema 与权限（validate_only）
          </Checkbox>
          <Checkbox checked={confirmSideEffect} onChange={(e) => setConfirmSideEffect(e.target.checked)}>
            确认执行潜在副作用（confirm_side_effect）
          </Checkbox>
          <Space size={6}>
            <Typography.Text type="secondary">审批单 ID：</Typography.Text>
            <InputNumber
              size="small"
              min={1}
              precision={0}
              placeholder="可选"
              value={approvalId}
              onChange={(v) => setApprovalId(v)}
            />
          </Space>
        </Space>

        {debugResp ? (
          <>
            <Alert
              type="success"
              showIcon
              message={debugResp.validated ? '策略与 Schema 校验通过' : '工具调用已返回受控结果'}
              description={
                <Space wrap>
                  <Tag>只读：{debugResp.read_only ? '是' : '否'}</Tag>
                  <Tag>风险等级：{debugResp.risk_level}</Tag>
                  <Tag>需审批：{debugResp.requires_approval ? '是' : '否'}</Tag>
                  {debugResp.trust_level ? <Tag color="orange">信任标记：{debugResp.trust_level}</Tag> : null}
                </Space>
              }
            />
            {debugResp.result !== undefined ? (
              <CodeEditor title="返回结果 (已脱敏)" language="json" readOnly height={200} value={safeJsonStringify(debugResp.result)} />
            ) : null}
          </>
        ) : null}
      </Space>
    </Modal>
  );
}
