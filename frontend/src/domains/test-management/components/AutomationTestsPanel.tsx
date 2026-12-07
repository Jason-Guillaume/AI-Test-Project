/**
 * 代码优先自动化资产：来自流水线结果采集或手动上传（JUnit XML / allure-results 压缩包）的稳定测试身份。
 * 未打 case_key 标签的测试保持独立；标签自动绑定默认 partial，需审核提升；改名或遗留归并均支持显式对账。
 */
import { SafetyCertificateOutlined, UploadOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, App, Button, Checkbox, Form, Input, InputNumber, Modal, Space, Table, Tag, Upload } from 'antd';
import type { UploadFile } from 'antd';
import { useState } from 'react';
import { executionApi, type AutomationIngestOut, type AutomationTestOut } from '@/domains/test-management/api/executionApi';
import { AutomationReconcileModal } from '@/domains/test-management/components/AutomationReconcileModal';
import { getErrorMessage } from '@/shared/api/httpClient';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

const MAPPING_TAG: Record<string, { label: string; color: string }> = {
  mapped_full: { label: '完整映射', color: 'green' },
  mapped_partial_review: { label: '待审核(部分)', color: 'gold' },
  unresolved_case_key: { label: '标签未匹配', color: 'orange' },
  independent: { label: '独立资产', color: 'default' },
  renamed: { label: '已改名', color: 'default' },
};

interface Props {
  projectId: number;
  onOpenRun?: (runId: number) => void;
}

export function AutomationTestsPanel({ projectId, onOpenRun }: Props) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [page, setPage] = useState(1);
  const [keyword, setKeyword] = useState('');
  const [uploadOpen, setUploadOpen] = useState(false);
  const [reconcileOpen, setReconcileOpen] = useState(false);
  const [file, setFile] = useState<UploadFile | null>(null);
  const [lastIngest, setLastIngest] = useState<AutomationIngestOut | null>(null);
  const [aliasing, setAliasing] = useState<AutomationTestOut | null>(null);
  const [aliasTarget, setAliasTarget] = useState<number | null>(null);
  const [form] = Form.useForm<{ source_key: string; run_identity: string; git_sha?: string; branch?: string; allow_amendment?: boolean }>();
  const key = ['project', projectId, 'automation-tests'];

  const tests = useQuery({
    queryKey: [...key, page, keyword],
    queryFn: () => executionApi.listAutomationTests(projectId, { page, page_size: 20, keyword: keyword || undefined }),
  });

  const ingest = useMutation({
    mutationFn: (v: { source_key: string; run_identity: string; git_sha?: string; branch?: string; allow_amendment?: boolean }) =>
      executionApi.ingestResults(projectId, file!.originFileObj as File, v),
    onSuccess: (r) => {
      setLastIngest(r);
      message.success(
        r.deduplicated
          ? '相同结果已导入过，未重复写入'
          : `已导入 ${r.logical_count} 个逻辑测试（${r.attempt_count} 次尝试${r.amendment_no ? `，修订 #${r.amendment_no}` : ''}）`,
      );
      setUploadOpen(false);
      setFile(null);
      form.resetFields();
      void queryClient.invalidateQueries({ queryKey: key });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const alias = useMutation({
    mutationFn: () => executionApi.aliasAutomationTest(projectId, aliasing!.id, aliasTarget!),
    onSuccess: () => {
      message.success('已标记改名，用例绑定已迁移到新身份');
      setAliasing(null);
      void queryClient.invalidateQueries({ queryKey: key });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={12}>
      <Space wrap>
        <Input.Search allowClear placeholder="搜索测试标识或名称" style={{ width: 260 }} onSearch={(v) => { setKeyword(v); setPage(1); }} />
        <Button icon={<UploadOutlined />} onClick={() => setUploadOpen(true)}>导入测试结果</Button>
        <Button icon={<SafetyCertificateOutlined />} onClick={() => setReconcileOpen(true)}>标签审核 / 遗留归并</Button>
      </Space>
      {lastIngest?.unresolved.length ? (
        <Alert
          type="warning"
          showIcon
          message={`${lastIngest.unresolved.length} 个 case_key 存在冲突、歧义或未匹配，未自动建立绑定`}
          description={lastIngest.unresolved.slice(0, 5).map((u) => `${String(u.case_key)}（${String(u.reason ?? '未匹配')}）`).join('、')}
          action={<Button size="small" onClick={() => setReconcileOpen(true)}>查看对账队列</Button>}
        />
      ) : null}
      <Table<AutomationTestOut>
        rowKey="id"
        size="small"
        loading={tests.isFetching}
        dataSource={tests.data?.items}
        scroll={{ x: 1020 }}
        pagination={{ current: page, pageSize: 20, total: tests.data?.total, onChange: setPage, showTotal: (t) => `共 ${t} 个自动化测试` }}
        locale={{ emptyText: '暂无代码自动化资产：运行带 JUnit/Allure 结果的流水线或导入结果后出现' }}
        columns={[
          { title: '#', dataIndex: 'id', width: 58 },
          { title: '稳定测试标识', ellipsis: true, render: (_, t) => `${t.canonical_key}${t.parameter_key ? ` [${t.parameter_key}]` : ''}` },
          { title: '稳定来源', width: 150, ellipsis: true, dataIndex: 'source_key' },
          { title: '最新结果', width: 90, render: (_, t) => (t.last_status ? <StatusTag value={t.last_status} /> : '—') },
          {
            title: '最近运行',
            width: 96,
            render: (_, t) =>
              t.latest_run_id && onOpenRun ? (
                <Button type="link" size="small" onClick={() => onOpenRun(t.latest_run_id!)}>#{t.latest_run_id}</Button>
              ) : (t.latest_run_id ? `#${t.latest_run_id}` : '—'),
          },
          { title: '提交', width: 84, render: (_, t) => t.last_git_sha.slice(0, 8) || '—' },
          {
            title: '映射与审核',
            width: 145,
            render: (_, t) => {
              const info = MAPPING_TAG[t.mapping_status ?? 'independent'] ?? MAPPING_TAG.independent;
              return (
                <Space size={4}>
                  <Tag color={info.color}>{info.label}</Tag>
                  {t.linked_case_ids?.length ? <Tag color="blue">{t.linked_case_ids.length}条</Tag> : null}
                </Space>
              );
            },
          },
          { title: '状态', width: 88, render: (_, t) => (t.status === 'renamed' ? <Tag>→ #{t.alias_of_id}</Tag> : <Tag color="green">有效</Tag>) },
          { title: '最近出现', width: 145, render: (_, t) => formatDateTime(t.last_seen_at) },
          { title: '', width: 84, render: (_, t) => (t.status === 'active' ? <Button type="link" size="small" onClick={() => setAliasing(t)}>标记改名</Button> : null) },
        ]}
      />
      <Modal
        open={uploadOpen}
        title="导入自动化测试结果"
        onCancel={() => setUploadOpen(false)}
        onOk={() => form.submit()}
        okButtonProps={{ disabled: !file }}
        confirmLoading={ingest.isPending}
        destroyOnHidden
      >
        <Alert
          type="info"
          showIcon
          style={{ marginBottom: 12 }}
          message="支持 JUnit XML 或 allure-results 压缩包；同来源与运行标识重复上传同内容自动幂等去重，内容变更默认 409 拒绝除非勾选修订。"
        />
        <Form form={form} layout="vertical" onFinish={(v) => ingest.mutate(v)}>
          <Form.Item name="source_key" label="来源标识" rules={[{ required: true }]} tooltip="例如 repo:codeup/orders，决定测试身份的命名空间">
            <Input placeholder="repo:codeup/orders" />
          </Form.Item>
          <Form.Item name="run_identity" label="运行标识" rules={[{ required: true }]}><Input placeholder="例如构建号 build-128" /></Form.Item>
          <Space>
            <Form.Item name="git_sha" label="提交 SHA"><Input style={{ width: 200 }} /></Form.Item>
            <Form.Item name="branch" label="分支"><Input style={{ width: 160 }} /></Form.Item>
          </Space>
          <Form.Item name="allow_amendment" valuePropName="checked">
            <Checkbox>允许对同一运行标识提交载荷修订批次（保留原记录）</Checkbox>
          </Form.Item>
          <Upload
            accept=".xml,.zip"
            maxCount={1}
            beforeUpload={() => false}
            fileList={file ? [file] : []}
            onChange={({ fileList }) => setFile(fileList[0] ?? null)}
          >
            <Button icon={<UploadOutlined />}>选择结果文件</Button>
          </Upload>
        </Form>
      </Modal>
      <Modal
        open={Boolean(aliasing)}
        title="标记为改名"
        onCancel={() => setAliasing(null)}
        onOk={() => alias.mutate()}
        okButtonProps={{ disabled: !aliasTarget }}
        confirmLoading={alias.isPending}
        destroyOnHidden
      >
        <p>旧身份：{aliasing?.canonical_key}</p>
        <Space>新身份 ID：<InputNumber min={1} value={aliasTarget} onChange={setAliasTarget} /></Space>
      </Modal>
      <AutomationReconcileModal projectId={projectId} open={reconcileOpen} onClose={() => setReconcileOpen(false)} />
    </Space>
  );
}
