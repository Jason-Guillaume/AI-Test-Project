import { Card, Space, Tag, Typography } from 'antd';
import type { ApiDebugResponse } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { formatDuration, safeJsonStringify } from '@/shared/lib/formatters';

export function ApiResponsePanel({ debugRes }: { debugRes: ApiDebugResponse | null }) {
  const responseLanguage = debugRes?.response_json != null
    ? 'json'
    : debugRes?.response_headers?.['content-type']?.includes('xml') ? 'xml' : 'plaintext';

  return (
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
            <Tag>{new TextEncoder().encode(debugRes.response_body).length} B</Tag>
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
            title="响应体"
            language={responseLanguage}
            readOnly
            height={220}
            value={
              debugRes.response_json !== null && debugRes.response_json !== undefined
                ? safeJsonStringify(debugRes.response_json)
                : debugRes.response_body || ''
            }
          />
          {(debugRes.assertion_results?.length || Object.keys(debugRes.extracted_variables ?? {}).length) ? (
            <CodeEditor title="断言与变量提取结果" readOnly height={160} value={safeJsonStringify({
              assertions: debugRes.assertion_results, variables: debugRes.extracted_variables,
            })} />
          ) : null}
        </Space>
      ) : (
        <Typography.Text type="secondary">点击「发送调试」后在此查看实时状态码、耗时与格式化响应体</Typography.Text>
      )}
    </Card>
  );
}
