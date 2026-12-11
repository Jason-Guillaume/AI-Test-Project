/**
 * 接口请求与响应可视化调试工作台：
 * 支持默认环境异步同步、Key-Value 表格/JSON 双视图、结构化认证与 Body 编辑、
 * 草稿态标注与“保存并发送”不阻塞调试、以及默认脱敏的 cURL 复制。
 */
import { CopyOutlined, SaveOutlined, SendOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Input, Select, Space, Tabs, Tag } from 'antd';
import { useEffect, useMemo, useRef, useState } from 'react';
import { ApiAuthEditor, ApiBodyEditor, type ApiBodyType } from './ApiAuthBodyPanel';
import { ApiResponsePanel } from './ApiResponsePanel';
import {
  isApiDraftDirty,
  snapshotFromApiDef,
  toStringRecord,
  type ApiDraftSnapshot,
} from '@/domains/api-testing/lib/apiDraftUtils';
import { apiTestingApi } from '@/domains/api-testing/api/apiTestingApi';
import { projectsApi } from '@/domains/projects/api/projectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ApiDebugResponse, ApiDefinitionOut, EnvironmentOut, Schemas, TestCaseOut } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { KeyValueEditor } from '@/shared/components/KeyValueEditor';
import { SplitWorkspace } from '@/shared/components/SplitWorkspace';
import { copyTextWithFallback } from '@/shared/lib/fileDownload';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

function redactCurlSecrets(curl: string): string {
  return curl.replace(
    /(-H\s+['"](?:Authorization|Cookie|X-Api-Key|X-Auth-Token|Api-Key|Token|Secret)[^:'"]*:\s*)([^'"]+)(['"])/gi,
    '$1***REDACTED***$3',
  );
}

export function ApiRequestWorkbench({
  projectId, apiDef, environments, casePreset,
}: {
  projectId: number;
  apiDef: ApiDefinitionOut;
  environments: EnvironmentOut[];
  casePreset?: { key: number; apiId: number; testCase: TestCaseOut } | null;
}) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();

  const [name, setName] = useState(apiDef.name);
  const [method, setMethod] = useState(apiDef.method);
  const [path, setPath] = useState(apiDef.path);
  const [envId, setEnvId] = useState<number | undefined>();
  const [baseUrlOverride, setBaseUrlOverride] = useState('');
  const [headers, setHeaders] = useState<Record<string, string>>(() => toStringRecord(apiDef.headers));
  const [queryParams, setQueryParams] = useState<Record<string, string>>(() => toStringRecord(apiDef.query_params));
  const [authConfig, setAuthConfig] = useState<Record<string, unknown>>(apiDef.auth_config ?? {});
  const [bodyType, setBodyType] = useState<ApiBodyType>((apiDef.body_type as ApiBodyType) || 'json');
  const [bodyText, setBodyText] = useState('{}');
  const [extractJson, setExtractJson] = useState('[]');
  const [assertionJson, setAssertionJson] = useState('[]');
  const [variablesJson, setVariablesJson] = useState('{}');
  const [debugRes, setDebugRes] = useState<ApiDebugResponse | null>(null);
  const appliedPresetKeyRef = useRef<number | null>(null);
  const draftCacheRef = useRef<Map<number, ApiDraftSnapshot>>(new Map());
  const prevApiIdRef = useRef<number>(apiDef.id);
  const latestDraftRef = useRef<{ apiId: number; dirty: boolean; snapshot: ApiDraftSnapshot } | null>(null);

  const credentialsQuery = useQuery({
    queryKey: queryKeys.projects.credentials(projectId),
    queryFn: () => projectsApi.listCredentials(projectId),
    enabled: Boolean(projectId),
  });

  // 修复异步加载环境列表时默认环境未选中的竞态
  useEffect(() => {
    if (envId === undefined && environments.length > 0) {
      setEnvId(environments.find((e) => e.is_default)?.id ?? environments[0]?.id);
    }
  }, [environments, envId]);

  useEffect(() => {
    const prevId = prevApiIdRef.current;
    if (prevId !== apiDef.id && latestDraftRef.current?.apiId === prevId) {
      if (latestDraftRef.current.dirty) {
        draftCacheRef.current.set(prevId, latestDraftRef.current.snapshot);
        message.info('已暂存上一接口的未保存草稿，切回时将自动恢复');
      } else {
        draftCacheRef.current.delete(prevId);
      }
    }
    prevApiIdRef.current = apiDef.id;
    const next = draftCacheRef.current.get(apiDef.id) ?? snapshotFromApiDef(apiDef);
    setName(next.name); setMethod(next.method); setPath(next.path);
    setHeaders(next.headers); setQueryParams(next.queryParams);
    setAuthConfig(next.authConfig); setBodyType(next.bodyType); setBodyText(next.bodyText);
    setDebugRes(null);
  }, [apiDef, message]);

  // 从「关联用例」Tab 一键载入请求体与断言规则到当前调试台；按 key 仅应用一次，防止保存接口刷新后误覆盖编辑内容
  useEffect(() => {
    if (!casePreset || casePreset.apiId !== apiDef.id || appliedPresetKeyRef.current === casePreset.key) return;
    appliedPresetKeyRef.current = casePreset.key;
    const { testCase } = casePreset;
    const td = testCase.test_data as Record<string, unknown> | undefined;
    if (td && Object.keys(td).length > 0) {
      setBodyType('json');
      setBodyText(safeJsonStringify(td.body ?? td));
    } else {
      setBodyType((apiDef.body_type as ApiBodyType) || 'json');
      setBodyText(typeof apiDef.body_content === 'string' ? apiDef.body_content : safeJsonStringify(apiDef.body_content ?? {}));
    }
    setAssertionJson(Array.isArray(testCase.assertions) && testCase.assertions.length > 0 ? safeJsonStringify(testCase.assertions) : '[]');
  }, [casePreset, apiDef]);

  const activeEnv = useMemo(() => environments.find((e) => e.id === envId), [environments, envId]);
  const variableHints = useMemo(() => Object.keys(activeEnv?.variables ?? {}), [activeEnv]);

  const needsSaveForDebug =
    method !== apiDef.method ||
    path !== apiDef.path ||
    JSON.stringify(authConfig) !== JSON.stringify(apiDef.auth_config ?? {});

  const currentSnapshot: ApiDraftSnapshot = { name, method, path, headers, queryParams, authConfig, bodyType, bodyText };
  const isDraftDirty = isApiDraftDirty(apiDef, currentSnapshot);
  latestDraftRef.current = { apiId: apiDef.id, dirty: isDraftDirty, snapshot: currentSnapshot };

  const saveMutation = useMutation({
    mutationFn: () => {
      const parsedBody = bodyType === 'raw' ? { ok: false as const } : safeJsonParse(bodyText || '{}');
      return apiTestingApi.updateApi(projectId, apiDef.id, {
        name, method: method as 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE' | 'HEAD' | 'OPTIONS',
        path, headers, query_params: queryParams, auth_config: authConfig, body_type: bodyType,
        body_content: bodyType === 'none' ? null : parsedBody.ok ? parsedBody.data : bodyText,
      });
    },
    onSuccess: () => {
      draftCacheRef.current.delete(apiDef.id);
      message.success('接口定义已保存');
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'apis'] });
    },
    onError: (e) => message.error(getErrorMessage(e, '保存失败')),
  });

  const debugMutation = useMutation({
    mutationFn: async () => {
      if (needsSaveForDebug) await saveMutation.mutateAsync();
      const b = bodyType === 'raw' ? { ok: false as const } : safeJsonParse(bodyText || '{}');
      const assertions = safeJsonParse<Schemas['ApiAssertionRule'][]>(assertionJson);
      const extractRules = safeJsonParse<Schemas['ApiExtractRule'][]>(extractJson);
      const variables = safeJsonParse<Record<string, unknown>>(variablesJson);
      if (!assertions.ok || !extractRules.ok || !variables.ok) throw new Error('请检查断言、提取规则和请求变量的 JSON 格式');
      return apiTestingApi.debugApi(projectId, apiDef.id, {
        environment_id: envId ?? null, base_url_override: baseUrlOverride.trim() || null,
        headers_override: headers, query_override: queryParams, body_type_override: bodyType,
        body_override: bodyType === 'none' ? undefined : b.ok ? b.data : bodyText || undefined,
        assertions: assertions.data, extract_rules: extractRules.data, variables: variables.data,
        timeout_seconds: 15, is_idempotent: true, max_retries: 0,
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
      const copied = await copyTextWithFallback(redactCurlSecrets(curl));
      if (copied) message.success('已复制脱敏后的 cURL 命令');
      else message.warning('浏览器阻止了自动复制，请检查剪贴板权限');
    } catch (e) {
      message.error(getErrorMessage(e, '导出 cURL 失败'));
    }
  };

  return (
    <div className="atp-page-shell">
      <Card size="small">
        <Space direction="vertical" style={{ width: '100%' }} size={10}>
          <Space style={{ width: '100%', justifyContent: 'space-between' }} wrap>
            <Space size={8} wrap>
              <Input value={name} onChange={(e) => setName(e.target.value)} style={{ width: 220, fontWeight: 600 }} placeholder="接口名称" />
              {isDraftDirty ? <Tag color="warning">未保存草稿</Tag> : <Tag color="success">已同步</Tag>}
            </Space>
            <Space wrap>
              <Select
                allowClear
                placeholder="选择环境"
                style={{ width: 190 }}
                value={envId}
                onChange={setEnvId}
                options={environments.map((e) => ({ value: e.id, label: `${e.name} (${e.base_url})` }))}
              />
              <Button icon={<CopyOutlined />} onClick={() => void handleExportCurl()}>复制 cURL（脱敏）</Button>
              <Button icon={<SaveOutlined />} loading={saveMutation.isPending} onClick={() => saveMutation.mutate()}>保存</Button>
            </Space>
          </Space>

          <div className="atp-request-form">
            <Input aria-label="覆盖基础地址" value={baseUrlOverride}
              onChange={(e) => setBaseUrlOverride(e.target.value)} placeholder="基础地址覆盖（选填，默认使用所选环境）" />
            <div className="atp-request-line">
              <Select aria-label="请求方法" value={method} onChange={setMethod}
                options={['GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'].map((m) => ({ value: m, label: m }))} />
              <Input aria-label="请求路径" value={path} onChange={(e) => setPath(e.target.value)} placeholder="/api/v1/resource" />
              <Button type="primary" icon={<SendOutlined />}
                loading={debugMutation.isPending || saveMutation.isPending} onClick={() => debugMutation.mutate()}>
                {needsSaveForDebug ? '保存并发送' : '发送调试'}
              </Button>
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
                label: `Query (${Object.keys(queryParams).length})`,
                children: <KeyValueEditor value={queryParams} onChange={setQueryParams} keyPlaceholder="Query 参数名" variableHints={variableHints} />,
              },
              {
                key: 'headers',
                label: `Headers (${Object.keys(headers).length})`,
                children: <KeyValueEditor value={headers} onChange={setHeaders} keyPlaceholder="Header 名（如 Content-Type）" variableHints={variableHints} />,
              },
              {
                key: 'auth',
                label: '认证配置',
                children: <ApiAuthEditor authConfig={authConfig} credentials={credentialsQuery.data ?? []} onChange={setAuthConfig} />,
              },
              {
                key: 'body',
                label: `Body (${bodyType})`,
                children: <ApiBodyEditor bodyType={bodyType} bodyText={bodyText} onBodyTypeChange={setBodyType} onBodyTextChange={setBodyText} variableHints={variableHints} />,
              },
              { key: 'extract', label: '变量提取', children: <CodeEditor language="json" height={180} value={extractJson} onChange={setExtractJson} title="规则数组：name、source、jsonpath" /> },
              { key: 'assertions', label: '响应断言', children: <CodeEditor height={180} value={assertionJson} onChange={setAssertionJson} title="断言数组：type、target、expected" /> },
              { key: 'variables', label: '请求变量', children: <CodeEditor height={180} value={variablesJson} onChange={setVariablesJson} /> },
            ]}
          />
        </Card>
        <ApiResponsePanel debugRes={debugRes} />
      </SplitWorkspace>
    </div>
  );
}
