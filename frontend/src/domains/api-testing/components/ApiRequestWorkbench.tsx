/**
 * 接口请求与响应调试工作台组件：
 * 支持环境选择、方法与路径编辑、Params/Headers/Auth/Body（Monaco JSON/YAML）/断言与变量提取，以及响应格式化查看。
 */
import { CopyOutlined, SaveOutlined, SendOutlined } from '@ant-design/icons';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Input, Select, Space, Tabs, Tag, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { apiTestingApi } from '@/domains/api-testing/api/apiTestingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ApiDebugResponse, ApiDefinitionOut, EnvironmentOut } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { formatDuration, safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

export function ApiRequestWorkbench({
  projectId,
  apiDef,
  environments,
}: {
  projectId: number;
  apiDef: ApiDefinitionOut;
  environments: EnvironmentOut[];
}) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();

  const [name, setName] = useState(apiDef.name);
  const [method, setMethod] = useState(apiDef.method);
  const [path, setPath] = useState(apiDef.path);
  const [envId, setEnvId] = useState<number | undefined>(environments.find((e) => e.is_default)?.id ?? environments[0]?.id);
  const [baseUrlOverride, setBaseUrlOverride] = useState('');
  const [headersJson, setHeadersJson] = useState('{}');
  const [queryJson, setQueryJson] = useState('{}');
  const [authJson, setAuthJson] = useState('{}');
  const [bodyText, setBodyText] = useState('{}');
  const [extractJson, setExtractJson] = useState('[\n  {"variable": "token", "jsonpath": "$.data.token"}\n]');
  const [debugRes, setDebugRes] = useState<ApiDebugResponse | null>(null);

  useEffect(() => {
    setName(apiDef.name);
    setMethod(apiDef.method);
    setPath(apiDef.path);
    setHeadersJson(safeJsonStringify(apiDef.headers ?? {}));
    setQueryJson(safeJsonStringify(apiDef.query_params ?? {}));
    setAuthJson(safeJsonStringify(apiDef.auth_config ?? {}));
    setBodyText(safeJsonStringify(apiDef.body_content ?? {}));
    setDebugRes(null);
  }, [apiDef]);

  const saveMutation = useMutation({
    mutationFn: () => {
      const h = safeJsonParse<Record<string, string>>(headersJson || '{}');
      const q = safeJsonParse<Record<string, string>>(queryJson || '{}');
      const a = safeJsonParse<Record<string, unknown>>(authJson || '{}');
      if (!h.ok || !q.ok || !a.ok) {
        throw new Error('Headers / Query / Auth 必须是合法的 JSON 对象');
      }
      const parsedBody = safeJsonParse(bodyText || '{}');
      return apiTestingApi.updateApi(projectId, apiDef.id, {
        name,
        method: method as 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE' | 'HEAD' | 'OPTIONS',
        path,
        headers: h.data,
        query_params: q.data,
        auth_config: a.data,
        body_content: parsedBody.ok ? parsedBody.data : bodyText,
      });
    },
    onSuccess: () => {
      message.success('接口定义已保存');
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'apis'] });
    },
    onError: (e) => message.error(getErrorMessage(e, '保存失败')),
  });

  const debugMutation = useMutation({
    mutationFn: () => {
      const h = safeJsonParse<Record<string, string>>(headersJson || '{}');
      const q = safeJsonParse<Record<string, string>>(queryJson || '{}');
      const b = safeJsonParse(bodyText || '{}');
      return apiTestingApi.debugApi(projectId, apiDef.id, {
        environment_id: envId ?? null,
        base_url_override: baseUrlOverride.trim() || null,
        headers_override: h.ok ? h.data : {},
        query_override: q.ok ? q.data : {},
        body_override: b.ok ? b.data : bodyText || undefined,
        timeout_seconds: 15,
        is_idempotent: true,
        max_retries: 0,
      });
    },
    onSuccess: (res) => {
      setDebugRes(res);
      void queryClient.invalidateQueries({ queryKey: queryKeys.apiTesting.debugHistories(projectId) });
    },
    onError: (e) => message.error(getErrorMessage(e, '调试请求失败')),
  });

  const handleExportCurl = async () => {
    try {
      const { curl } = await apiTestingApi.exportCurl(projectId, apiDef.id);
      await navigator.clipboard.writeText(curl);
      message.success('cURL 命令已复制到剪贴板');
    } catch (e) {
      message.error(getErrorMessage(e, '导出 cURL 失败'));
    }
  };

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={12}>
      <Card size="small">
        <Space direction="vertical" style={{ width: '100%' }} size={10}>
          <Space style={{ width: '100%', justifyContent: 'space-between' }} wrap>
            <Input
              value={name}
              onChange={(e) => setName(e.target.value)}
              style={{ width: 280, fontWeight: 600 }}
              placeholder="接口名称"
            />
            <Space wrap>
              <Select
                allowClear
                placeholder="选择环境"
                style={{ width: 170 }}
                value={envId}
                onChange={setEnvId}
                options={environments.map((e) => ({ value: e.id, label: `${e.name} (${e.base_url})` }))}
              />
              <Button icon={<CopyOutlined />} onClick={() => void handleExportCurl()}>
                复制 cURL
              </Button>
              <Button icon={<SaveOutlined />} loading={saveMutation.isPending} onClick={() => saveMutation.mutate()}>
                保存
              </Button>
            </Space>
          </Space>

          <Space.Compact style={{ width: '100%' }}>
            <Select
              value={method}
              onChange={setMethod}
              style={{ width: 105 }}
              options={['GET', 'POST', 'PUT', 'PATCH', 'DELETE'].map((m) => ({ value: m, label: m }))}
            />
            <Input
              value={baseUrlOverride}
              onChange={(e) => setBaseUrlOverride(e.target.value)}
              placeholder="可选：覆盖 Base URL（留空则使用所选环境）"
              style={{ width: '34%' }}
            />
            <Input value={path} onChange={(e) => setPath(e.target.value)} placeholder="/api/v1/resource" />
            <Button
              type="primary"
              icon={<SendOutlined />}
              loading={debugMutation.isPending}
              onClick={() => debugMutation.mutate()}
            >
              发送调试
            </Button>
          </Space.Compact>
        </Space>
      </Card>

      <Card size="small" title="请求配置">
        <Tabs
          size="small"
          items={[
            {
              key: 'params',
              label: 'Query 参数',
              children: <CodeEditor language="json" height={180} value={queryJson} onChange={setQueryJson} />,
            },
            {
              key: 'headers',
              label: 'Headers',
              children: <CodeEditor language="json" height={180} value={headersJson} onChange={setHeadersJson} />,
            },
            {
              key: 'auth',
              label: '认证配置',
              children: <CodeEditor language="json" height={180} value={authJson} onChange={setAuthJson} />,
            },
            {
              key: 'body',
              label: 'Body (JSON/YAML)',
              children: <CodeEditor language="json" height={200} value={bodyText} onChange={setBodyText} />,
            },
            {
              key: 'extract',
              label: '断言与变量提取',
              children: <CodeEditor language="json" height={180} value={extractJson} onChange={setExtractJson} />,
            },
          ]}
        />
      </Card>

      <Card
        size="small"
        title="响应结果"
        extra={
          debugRes ? (
            <Space size={8}>
              <Tag color={debugRes.response_status && debugRes.response_status < 400 ? 'success' : 'error'}>
                HTTP {debugRes.response_status ?? 'ERR'}
              </Tag>
              <Tag>{formatDuration(debugRes.duration_ms)}</Tag>
            </Space>
          ) : null
        }
      >
        {debugRes ? (
          <Space direction="vertical" style={{ width: '100%' }} size={8}>
            {debugRes.error_message ? (
              <Typography.Text type="danger">{debugRes.error_message}</Typography.Text>
            ) : null}
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              请求地址：{debugRes.resolved_url}
            </Typography.Text>
            <CodeEditor
              title="Response Body"
              language="json"
              readOnly
              height={220}
              value={
                debugRes.response_json !== null && debugRes.response_json !== undefined
                  ? safeJsonStringify(debugRes.response_json)
                  : debugRes.response_body || ''
              }
            />
          </Space>
        ) : (
          <Typography.Text type="secondary">点击「发送调试」后在此查看实时状态码、耗时与格式化响应体</Typography.Text>
        )}
      </Card>
    </Space>
  );
}
