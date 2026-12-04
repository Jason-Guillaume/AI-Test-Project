/**
 * 接口调试响应结果面板：分标签展示格式化响应体、响应头表格、断言与变量提取结果及执行日志。
 */
import { CopyOutlined } from '@ant-design/icons';
import { App, Button, Card, Space, Table, Tabs, Tag, Typography } from 'antd';
import type { ApiDebugResponse } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { copyTextWithFallback } from '@/shared/lib/fileDownload';
import { formatDuration, safeJsonStringify } from '@/shared/lib/formatters';

export function ApiResponsePanel({ debugRes }: { debugRes: ApiDebugResponse | null }) {
  const { message } = App.useApp();
  const responseLanguage = debugRes?.response_json != null
    ? 'json'
    : debugRes?.response_headers?.['content-type']?.includes('xml')
      ? 'xml'
      : 'plaintext';

  const bodyDisplay = debugRes
    ? debugRes.response_json !== null && debugRes.response_json !== undefined
      ? safeJsonStringify(debugRes.response_json)
      : debugRes.response_body || ''
    : '';

  const headerRows = Object.entries(debugRes?.response_headers ?? {}).map(([k, v]) => ({
    key: k,
    name: k,
    value: String(v),
  }));
  const extractedRows = Object.entries(debugRes?.extracted_variables ?? {}).map(([k, v]) => ({
    key: k,
    name: k,
    value: typeof v === 'string' ? v : JSON.stringify(v),
  }));

  return (
    <Card
      size="small"
      title="响应结果"
      extra={
        debugRes ? (
          <Space size={6} wrap>
            <Tag color={debugRes.response_status && debugRes.response_status < 400 ? 'success' : 'error'}>
              HTTP {debugRes.response_status ?? 'ERR'}
            </Tag>
            <Tag>{formatDuration(debugRes.duration_ms)}</Tag>
            <Tag>{new TextEncoder().encode(debugRes.response_body).length} B</Tag>
            <Button
              size="small"
              icon={<CopyOutlined />}
              onClick={() =>
                void copyTextWithFallback(bodyDisplay).then((ok) =>
                  ok ? message.success('响应体已复制') : message.warning('复制失败'),
                )
              }
            >
              复制响应
            </Button>
          </Space>
        ) : null
      }
    >
      {debugRes ? (
        <Space direction="vertical" style={{ width: '100%' }} size={8}>
          {debugRes.error_message ? (
            <Typography.Text type="danger">{debugRes.error_message}</Typography.Text>
          ) : null}
          <Typography.Text type="secondary" style={{ fontSize: 12 }} ellipsis={{ tooltip: debugRes.resolved_url }}>
            请求地址：{debugRes.resolved_url}
          </Typography.Text>
          <Tabs
            size="small"
            items={[
              {
                key: 'body',
                label: '响应体',
                children: <CodeEditor language={responseLanguage} readOnly height={230} value={bodyDisplay} />,
              },
              {
                key: 'headers',
                label: `响应头 (${headerRows.length})`,
                children: (
                  <Table
                    size="small"
                    pagination={false}
                    scroll={{ y: 210 }}
                    dataSource={headerRows}
                    columns={[
                      { title: 'Header', dataIndex: 'name', width: 170 },
                      { title: '值', dataIndex: 'value', ellipsis: true },
                    ]}
                  />
                ),
              },
              {
                key: 'assertions',
                label: `断言与提取 (${(debugRes.assertion_results?.length ?? 0) + extractedRows.length})`,
                children: (
                  <Space direction="vertical" style={{ width: '100%' }} size={8}>
                    {(debugRes.assertion_results ?? []).length > 0 ? (
                      <Table
                        size="small"
                        pagination={false}
                        rowKey={(_, idx) => String(idx)}
                        dataSource={debugRes.assertion_results}
                        columns={[
                          { title: '类型', dataIndex: 'type', width: 110 },
                          { title: '目标', dataIndex: 'target', ellipsis: true },
                          {
                            title: '结果',
                            dataIndex: 'passed',
                            width: 80,
                            render: (p: boolean) => <Tag color={p ? 'success' : 'error'}>{p ? '通过' : '失败'}</Tag>,
                          },
                          { title: '详情', dataIndex: 'message', ellipsis: true },
                        ]}
                      />
                    ) : (
                      <Typography.Text type="secondary" style={{ fontSize: 12 }}>未配置响应断言</Typography.Text>
                    )}
                    {extractedRows.length > 0 ? (
                      <Table
                        size="small"
                        pagination={false}
                        dataSource={extractedRows}
                        columns={[
                          { title: '提取变量', dataIndex: 'name', width: 150 },
                          { title: '提取值', dataIndex: 'value', ellipsis: true },
                        ]}
                      />
                    ) : null}
                  </Space>
                ),
              },
            ]}
          />
        </Space>
      ) : (
        <Typography.Text type="secondary">点击「发送调试」后在此查看实时状态码、耗时、响应头与格式化响应体</Typography.Text>
      )}
    </Card>
  );
}
