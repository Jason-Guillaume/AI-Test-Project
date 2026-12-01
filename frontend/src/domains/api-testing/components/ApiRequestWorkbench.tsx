/**
 * 接口请求与响应调试工作台组件：
 * 支持环境选择、方法与路径编辑、Params/Headers/Auth/Body（Monaco JSON/YAML）/断言与变量提取，以及响应格式化查看。
 */
import { CopyOutlined, SaveOutlined, SendOutlined } from '@ant-design/icons';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Input, Select, Space, Tabs, Tooltip } from 'antd';
import { useEffect, useState } from 'react';
import { ApiResponsePanel } from './ApiResponsePanel';
import { apiTestingApi } from '@/domains/api-testing/api/apiTestingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ApiDebugResponse, ApiDefinitionOut, EnvironmentOut, Schemas } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { SplitWorkspace } from '@/shared/components/SplitWorkspace';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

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
  const [extractJson, setExtractJson] = useState('[]');
  const [assertionJson, setAssertionJson] = useState('[]');
  const [variablesJson, setVariablesJson] = useState('{}');
  const requestNeedsSave = method !== apiDef.method || path !== apiDef.path
    || authJson !== safeJsonStringify(apiDef.auth_config ?? {});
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
      const assertions = safeJsonParse<Schemas['ApiAssertionRule'][]>(assertionJson);
      const extractRules = safeJsonParse<Schemas['ApiExtractRule'][]>(extractJson);
      const variables = safeJsonParse<Record<string, unknown>>(variablesJson);
      if (!h.ok || !q.ok || !assertions.ok || !extractRules.ok || !variables.ok) {
        throw new Error('请检查请求参数、断言、提取规则和变量的 JSON 格式');
      }
      return apiTestingApi.debugApi(projectId, apiDef.id, {
        environment_id: envId ?? null,
        base_url_override: baseUrlOverride.trim() || null,
        headers_override: h.data,
        query_override: q.data,
        body_override: apiDef.body_type === 'none' ? undefined : (b.ok ? b.data : bodyText || undefined),
        assertions: assertions.data,
        extract_rules: extractRules.data,
        variables: variables.data,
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
    <div className="atp-page-shell">
      <Card size="small">
        <Space direction="vertical" style={{ width: '100%' }} size={10}>
          <Space style={{ width: '100%', justifyContent: 'space-between' }} wrap>
            <Input
              value={name}
              onChange={(e) => setName(e.target.value)}
              style={{ width: 200, fontWeight: 600 }}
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

          <div className="atp-request-form">
            <Input
              aria-label="覆盖基础地址"
              value={baseUrlOverride}
              onChange={(e) => setBaseUrlOverride(e.target.value)}
              placeholder="基础地址（选填，默认使用所选环境）"
            />
            <div className="atp-request-line">
              <Select
                aria-label="请求方法"
                value={method}
                options={['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'].map((m) => ({ value: m, label: m }))}
                onChange={setMethod}
              />
              <Input aria-label="请求路径" value={path} onChange={(e) => setPath(e.target.value)} placeholder="/api/v1/resource" />
              <Tooltip title={requestNeedsSave ? '请先保存请求方法、路径或认证变更' : undefined}>
                <span>
                  <Button type="primary" icon={<SendOutlined />} loading={debugMutation.isPending}
                    disabled={requestNeedsSave || saveMutation.isPending} onClick={() => debugMutation.mutate()}>
                    发送调试
                  </Button>
                </span>
              </Tooltip>
            </div>
          </div>
        </Space>
      </Card>

      <SplitWorkspace sizes={[52, 48]} minimums={[40, 34]} label="调整请求与响应宽度" wide>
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
              label: '变量提取',
              children: <CodeEditor language="json" height={180} value={extractJson} onChange={setExtractJson} title="规则数组：name、source、jsonpath" />,
            },
            {
              key: 'assertions',
              label: '响应断言',
              children: <CodeEditor height={180} value={assertionJson} onChange={setAssertionJson} title="断言数组：type、target、expected" />,
            },
            {
              key: 'variables',
              label: '请求变量',
              children: <CodeEditor height={180} value={variablesJson} onChange={setVariablesJson} />,
            },
          ]}
        />
      </Card>

        <ApiResponsePanel debugRes={debugRes} />
      </SplitWorkspace>
    </div>
  );
}
