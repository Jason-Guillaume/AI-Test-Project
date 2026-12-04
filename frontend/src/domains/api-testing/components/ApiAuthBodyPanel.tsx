/**
 * 接口工作台结构化认证配置与 Body 编辑器子组件。
 * 支持无认证/Bearer/Basic/API Key 可视化配置与 JSON 高级视图互切，以及多种 Body 类型切换。
 */
import { Alert, Button, Form, Input, Segmented, Select, Space, Typography } from 'antd';
import { useState } from 'react';
import type { CredentialOut } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { KeyValueEditor } from '@/shared/components/KeyValueEditor';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

export type ApiBodyType = 'none' | 'json' | 'form' | 'multipart' | 'raw';

export function ApiAuthEditor({
  authConfig,
  credentials,
  onChange,
}: {
  authConfig: Record<string, unknown>;
  credentials: CredentialOut[];
  onChange: (next: Record<string, unknown>) => void;
}) {
  const [viewMode, setViewMode] = useState<'form' | 'json'>('form');
  const [jsonText, setJsonText] = useState(() => safeJsonStringify(authConfig));
  const [jsonErr, setJsonErr] = useState<string | null>(null);

  const authType = String(authConfig.type ?? 'none') as 'none' | 'bearer' | 'basic' | 'api_key';

  const patchAuth = (patch: Record<string, unknown>) => {
    const next = { ...authConfig, ...patch };
    setJsonText(safeJsonStringify(next));
    onChange(next);
  };

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={8}>
      <Space style={{ width: '100%', justifyContent: 'space-between' }} wrap>
        <Select
          size="small"
          style={{ width: 190 }}
          value={authType}
          onChange={(nextType) => {
            const preserved = authConfig._tags ? { _tags: authConfig._tags } : {};
            const next = nextType === 'none' ? preserved : { ...preserved, type: nextType };
            setJsonText(safeJsonStringify(next));
            onChange(next);
          }}
          options={[
            { value: 'none', label: '无认证 (None)' },
            { value: 'bearer', label: 'Bearer Token' },
            { value: 'basic', label: 'Basic Auth' },
            { value: 'api_key', label: 'API Key' },
          ]}
        />
        <Segmented
          size="small"
          value={viewMode}
          onChange={(v) => {
            if (v === 'json') {
              setJsonText(safeJsonStringify(authConfig));
              setJsonErr(null);
            }
            setViewMode(v as 'form' | 'json');
          }}
          options={[
            { label: '表单视图', value: 'form' },
            { label: 'JSON 视图', value: 'json' },
          ]}
        />
      </Space>

      {viewMode === 'json' ? (
        <Space direction="vertical" style={{ width: '100%' }} size={6}>
          {jsonErr ? <Alert type="warning" showIcon message={jsonErr} /> : null}
          <CodeEditor
            language="json"
            height={170}
            value={jsonText}
            onChange={(text) => {
              setJsonText(text);
              const parsed = safeJsonParse<Record<string, unknown>>(text || '{}');
              if (!parsed.ok || typeof parsed.data !== 'object' || !parsed.data || Array.isArray(parsed.data)) {
                setJsonErr('认证配置必须是合法 JSON 对象');
                return;
              }
              setJsonErr(null);
              onChange(parsed.data);
            }}
          />
        </Space>
      ) : authType === 'none' ? (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          当前未配置认证头。如需携带敏感凭据，建议引用项目凭据库或 {'{{token}}'} 变量而非硬编码明文。
        </Typography.Text>
      ) : (
        <Form layout="vertical" size="small">
          <Form.Item label="引用项目凭据（推荐，避免明文落库）" style={{ marginBottom: 8 }}>
            <Select
              allowClear
              placeholder="选择项目级加密凭据"
              value={typeof authConfig.credential_id === 'number' ? authConfig.credential_id : undefined}
              onChange={(credential_id) => patchAuth({ credential_id: credential_id ?? null })}
              options={credentials.map((c) => ({ value: c.id, label: `${c.name} (${c.kind})` }))}
            />
          </Form.Item>
          {authType === 'bearer' ? (
            <Form.Item label="Token 或变量占位符" style={{ marginBottom: 8 }}>
              <Input
                placeholder="例如：{{access_token}}"
                value={String(authConfig.token ?? '')}
                onChange={(e) => patchAuth({ token: e.target.value })}
              />
            </Form.Item>
          ) : null}
          {authType === 'basic' ? (
            <Space style={{ width: '100%' }} size={8}>
              <Input
                placeholder="用户名（如 {{username}}）"
                value={String(authConfig.username ?? '')}
                onChange={(e) => patchAuth({ username: e.target.value })}
              />
              <Input.Password
                placeholder="密码或 {{password}}"
                value={String(authConfig.password ?? '')}
                onChange={(e) => patchAuth({ password: e.target.value })}
              />
            </Space>
          ) : null}
          {authType === 'api_key' ? (
            <Space style={{ width: '100%' }} size={8} wrap>
              <Input
                style={{ width: 160 }}
                placeholder="Header / Query 键名"
                value={String(authConfig.header_name ?? 'X-API-Key')}
                onChange={(e) => patchAuth({ header_name: e.target.value })}
              />
              <Input
                style={{ width: 220 }}
                placeholder="值或 {{api_key}}"
                value={String(authConfig.value ?? '')}
                onChange={(e) => patchAuth({ value: e.target.value })}
              />
            </Space>
          ) : null}
        </Form>
      )}
    </Space>
  );
}

export function ApiBodyEditor({
  bodyType,
  bodyText,
  onBodyTypeChange,
  onBodyTextChange,
  variableHints,
}: {
  bodyType: ApiBodyType;
  bodyText: string;
  onBodyTypeChange: (next: ApiBodyType) => void;
  onBodyTextChange: (next: string) => void;
  variableHints?: string[];
}) {
  const parsedKv = safeJsonParse<Record<string, string>>(bodyText || '{}');
  const kvObj =
    parsedKv.ok && parsedKv.data && typeof parsedKv.data === 'object' && !Array.isArray(parsedKv.data)
      ? parsedKv.data
      : {};

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={8}>
      <Space style={{ width: '100%', justifyContent: 'space-between' }} wrap>
        <Segmented
          size="small"
          value={bodyType}
          onChange={(v) => onBodyTypeChange(v as ApiBodyType)}
          options={[
            { label: 'None', value: 'none' },
            { label: 'JSON', value: 'json' },
            { label: 'Form', value: 'form' },
            { label: 'Multipart', value: 'multipart' },
            { label: 'Raw', value: 'raw' },
          ]}
        />
        {bodyType === 'json' ? (
          <Button
            size="small"
            onClick={() => {
              const res = safeJsonParse(bodyText || '{}');
              if (res.ok) onBodyTextChange(safeJsonStringify(res.data));
            }}
          >
            格式化 JSON
          </Button>
        ) : null}
      </Space>

      {bodyType === 'none' ? (
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          当前请求不携带 Body（GET / DELETE 等方法常用）。
        </Typography.Text>
      ) : bodyType === 'form' || bodyType === 'multipart' ? (
        <KeyValueEditor
          value={kvObj}
          onChange={(next) => onBodyTextChange(safeJsonStringify(next))}
          keyPlaceholder="表单字段名"
          valuePlaceholder="字段值（支持 {{变量}}）"
          variableHints={variableHints}
        />
      ) : (
        <CodeEditor
          language={bodyType === 'json' ? 'json' : 'plaintext'}
          height={190}
          value={bodyText}
          onChange={onBodyTextChange}
        />
      )}
    </Space>
  );
}
