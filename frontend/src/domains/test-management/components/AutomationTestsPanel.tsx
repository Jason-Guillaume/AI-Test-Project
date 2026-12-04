/**
 * 代码优先自动化资产：来自流水线结果采集或手动上传（JUnit XML / allure-results 压缩包）的稳定测试身份。
 * 未打 case_key 标签的测试保持独立，不会为其批量生成业务用例；改名或参数变化通过“标记为改名”显式对账。
 */
import { UploadOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Form, Input, InputNumber, Modal, Space, Table, Tag, Upload } from 'antd';
import type { UploadFile } from 'antd';
import { useState } from 'react';
import { executionApi, type AutomationIngestOut, type AutomationTestOut } from '@/domains/test-management/api/executionApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

export function AutomationTestsPanel({ projectId }: { projectId: number }) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [page, setPage] = useState(1);
  const [keyword, setKeyword] = useState('');
  const [uploadOpen, setUploadOpen] = useState(false);
  const [file, setFile] = useState<UploadFile | null>(null);
  const [lastIngest, setLastIngest] = useState<AutomationIngestOut | null>(null);
  const [aliasing, setAliasing] = useState<AutomationTestOut | null>(null);
  const [aliasTarget, setAliasTarget] = useState<number | null>(null);
  const [form] = Form.useForm<{ source_key: string; run_identity: string; git_sha?: string; branch?: string }>();
  const key = ['project', projectId, 'automation-tests'];
  const tests = useQuery({
    queryKey: [...key, page, keyword],
    queryFn: () => executionApi.listAutomationTests(projectId, { page, page_size: 20, keyword: keyword || undefined }),
  });
  const ingest = useMutation({
    mutationFn: (v: { source_key: string; run_identity: string; git_sha?: string; branch?: string }) =>
      executionApi.ingestResults(projectId, file!.originFileObj as File, v),
    onSuccess: (r) => {
      setLastIngest(r);
      message.success(r.deduplicated ? '相同结果已导入过，未重复写入' : `已导入 ${r.logical_count} 个逻辑测试（${r.attempt_count} 次尝试）`);
      setUploadOpen(false);
      setFile(null);
      void queryClient.invalidateQueries({ queryKey: key });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });
  const alias = useMutation({
    mutationFn: () => executionApi.aliasAutomationTest(projectId, aliasing!.id, aliasTarget!),
    onSuccess: () => { message.success('已标记改名，用例绑定已迁移到新身份'); setAliasing(null); void queryClient.invalidateQueries({ queryKey: key }); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={12}>
      <Space wrap>
        <Input.Search allowClear placeholder="搜索测试标识或名称" style={{ width: 260 }} onSearch={(v) => { setKeyword(v); setPage(1); }} />
        <Button icon={<UploadOutlined />} onClick={() => setUploadOpen(true)}>导入测试结果</Button>
      </Space>
      {lastIngest?.unresolved.length ? (
        <Alert type="warning" showIcon message={`${lastIngest.unresolved.length} 个 case_key 未匹配到用例，需在用例中补充编号后重新导入`}
          description={lastIngest.unresolved.slice(0, 5).map((u) => String(u.case_key)).join('、')} />
      ) : null}
      <Table<AutomationTestOut> rowKey="id" size="small" loading={tests.isFetching} dataSource={tests.data?.items} scroll={{ x: 900 }}
        pagination={{ current: page, pageSize: 20, total: tests.data?.total, onChange: setPage, showTotal: (t) => `共 ${t} 个自动化测试` }}
        locale={{ emptyText: '暂无代码自动化资产：运行带 JUnit/Allure 结果的流水线或导入结果后出现' }}
        columns={[
          { title: '#', dataIndex: 'id', width: 60 },
          { title: '测试标识', ellipsis: true, render: (_, t) => `${t.canonical_key}${t.parameter_key ? ` [${t.parameter_key}]` : ''}` },
          { title: '来源', width: 160, ellipsis: true, dataIndex: 'source_key' },
          { title: '最新结果', width: 90, render: (_, t) => (t.last_status ? <StatusTag value={t.last_status} /> : '—') },
          { title: '提交', width: 90, render: (_, t) => t.last_git_sha.slice(0, 8) || '—' },
          { title: '用例映射', width: 110, render: (_, t) => (t.linked_case_ids?.length ? <Tag color="blue">{t.linked_case_ids.length} 条用例</Tag> : <Tag>独立</Tag>) },
          { title: '状态', width: 80, render: (_, t) => (t.status === 'renamed' ? <Tag>已改名 → #{t.alias_of_id}</Tag> : <Tag color="green">有效</Tag>) },
          { title: '最近出现', width: 150, render: (_, t) => formatDateTime(t.last_seen_at) },
          { title: '', width: 90, render: (_, t) => (t.status === 'active' ? <Button type="link" size="small" onClick={() => setAliasing(t)}>标记改名</Button> : null) },
        ]} />
      <Modal open={uploadOpen} title="导入自动化测试结果" onCancel={() => setUploadOpen(false)} onOk={() => form.submit()}
        okButtonProps={{ disabled: !file }} confirmLoading={ingest.isPending} destroyOnHidden>
        <Alert type="info" showIcon style={{ marginBottom: 12 }}
          message="支持 JUnit XML 或 allure-results 目录打包的 .zip；同一来源 + 运行标识 + 文件内容重复导入不会产生重复结果。" />
        <Form form={form} layout="vertical" onFinish={(v) => ingest.mutate(v)}>
          <Form.Item name="source_key" label="来源标识" rules={[{ required: true }]} tooltip="例如 repo:codeup/orders，决定测试身份的命名空间">
            <Input placeholder="repo:codeup/orders" />
          </Form.Item>
          <Form.Item name="run_identity" label="运行标识" rules={[{ required: true }]}><Input placeholder="例如构建号 build-128" /></Form.Item>
          <Space>
            <Form.Item name="git_sha" label="提交 SHA"><Input style={{ width: 200 }} /></Form.Item>
            <Form.Item name="branch" label="分支"><Input style={{ width: 160 }} /></Form.Item>
          </Space>
          <Upload accept=".xml,.zip" maxCount={1} beforeUpload={() => false} fileList={file ? [file] : []}
            onChange={({ fileList }) => setFile(fileList[0] ?? null)}>
            <Button icon={<UploadOutlined />}>选择结果文件</Button>
          </Upload>
        </Form>
      </Modal>
      <Modal open={Boolean(aliasing)} title="标记为改名" onCancel={() => setAliasing(null)} onOk={() => alias.mutate()}
        okButtonProps={{ disabled: !aliasTarget }} confirmLoading={alias.isPending} destroyOnHidden>
        <p>旧身份：{aliasing?.canonical_key}</p>
        <Space>新身份 ID：<InputNumber min={1} value={aliasTarget} onChange={setAliasTarget} /></Space>
      </Modal>
    </Space>
  );
}
