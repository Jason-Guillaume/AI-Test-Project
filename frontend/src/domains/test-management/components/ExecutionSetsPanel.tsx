/**
 * 执行集：用例库内可复用的选择清单。成员引用用例或目录（是否包含子目录需显式勾选），同一用例可出现在多个执行集中且不会被复制。
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Checkbox, Drawer, Empty, Form, Input, List, Modal, Popconfirm, Select, Space, Tag, Typography } from 'antd';
import { useState } from 'react';
import { executionApi, type ExecutionSetMemberIn, type ExecutionSetOut } from '@/domains/test-management/api/executionApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { TestSuiteOut } from '@/shared/api/types';

interface ExecutionSetsPanelProps {
  projectId: number;
  suites: TestSuiteOut[];
  selectedCaseIds: number[];
  onRun: (set: ExecutionSetOut) => void;
}

export function ExecutionSetsPanel({ projectId, suites, selectedCaseIds, onRun }: ExecutionSetsPanelProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [creating, setCreating] = useState(false);
  const [editingId, setEditingId] = useState<number | null>(null);
  const [form] = Form.useForm<{ name: string; description?: string; useSelection: boolean; suite_id?: number; include_children: boolean }>();
  const key = ['project', projectId, 'execution-sets'];
  const sets = useQuery({ queryKey: key, queryFn: () => executionApi.listSets(projectId) });
  const detail = useQuery({
    queryKey: [...key, editingId],
    queryFn: () => executionApi.getSet(projectId, editingId!),
    enabled: Boolean(editingId),
  });
  const invalidate = () => void queryClient.invalidateQueries({ queryKey: key });

  const create = useMutation({
    mutationFn: (v: { name: string; description?: string; useSelection: boolean; suite_id?: number; include_children: boolean }) => {
      const members: ExecutionSetMemberIn[] = [];
      if (v.suite_id) members.push({ suite_id: v.suite_id, include_children: v.include_children });
      if (v.useSelection) selectedCaseIds.forEach((id) => members.push({ case_id: id, include_children: false }));
      return executionApi.createSet(projectId, { name: v.name, description: v.description ?? '', members });
    },
    onSuccess: (s) => { message.success(`已创建执行集，共 ${s.case_count} 条用例`); setCreating(false); form.resetFields(); invalidate(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });
  const saveMembers = useMutation({
    mutationFn: (members: ExecutionSetMemberIn[]) =>
      executionApi.updateSet(projectId, editingId!, { members, expected_version: detail.data?.version }),
    onSuccess: (s) => { message.success(`执行集已更新，共 ${s.case_count} 条用例`); invalidate(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });
  const archive = useMutation({
    mutationFn: (id: number) => executionApi.archiveSet(projectId, id, true),
    onSuccess: () => { message.success('执行集已归档'); invalidate(); },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const currentMembers: ExecutionSetMemberIn[] = (detail.data?.members ?? []).map((m) => ({
    case_id: m.case_id ?? undefined, suite_id: m.suite_id ?? undefined, include_children: m.include_children,
  }));

  return (
    <Space direction="vertical" style={{ width: '100%' }} size={8}>
      <Button block onClick={() => { form.setFieldsValue({ useSelection: selectedCaseIds.length > 0, include_children: false }); setCreating(true); }}>
        新建执行集{selectedCaseIds.length ? `（含所选 ${selectedCaseIds.length} 条）` : ''}
      </Button>
      <List<ExecutionSetOut>
        itemLayout="vertical"
        size="small" loading={sets.isFetching} dataSource={sets.data ?? []}
        locale={{ emptyText: <Empty description="暂无执行集" image={Empty.PRESENTED_IMAGE_SIMPLE} /> }}
        renderItem={(s) => (
          <List.Item
            style={{ paddingInline: 4 }}
            actions={[
              <Button key="run" size="small" type="link" style={{ padding: 0 }} onClick={() => onRun(s)} disabled={!s.case_count}>运行</Button>,
              <Button key="edit" size="small" type="link" style={{ padding: 0 }} onClick={() => setEditingId(s.id)}>成员</Button>,
              <Popconfirm key="archive" title="归档该执行集？用例不受影响。" onConfirm={() => archive.mutate(s.id)}>
                <Button size="small" type="link" danger style={{ padding: 0 }}>归档</Button>
              </Popconfirm>,
            ]}
          >
            <Space direction="vertical" size={4} style={{ width: '100%' }}>
              <Typography.Text strong>{s.name}</Typography.Text>
              <Space size={4} wrap><Tag>{s.case_count} 条用例</Tag><Tag>v{s.version}</Tag></Space>
            </Space>
          </List.Item>
        )}
      />
      <Modal open={creating} title="新建执行集" onCancel={() => setCreating(false)} onOk={() => form.submit()} confirmLoading={create.isPending} destroyOnHidden>
        <Form form={form} layout="vertical" onFinish={(v) => create.mutate(v)}>
          <Form.Item name="name" label="名称" rules={[{ required: true, message: '请输入名称' }]}><Input maxLength={200} /></Form.Item>
          <Form.Item name="description" label="说明"><Input.TextArea rows={2} /></Form.Item>
          <Form.Item name="useSelection" valuePropName="checked">
            <Checkbox disabled={!selectedCaseIds.length}>加入当前所选的 {selectedCaseIds.length} 条用例</Checkbox>
          </Form.Item>
          <Space>
            <Form.Item name="suite_id" label="引用目录（可选）">
              <Select allowClear style={{ width: 220 }} options={suites.map((s) => ({ value: s.id, label: s.name }))} />
            </Form.Item>
            <Form.Item name="include_children" valuePropName="checked" label=" ">
              <Checkbox>包含子目录</Checkbox>
            </Form.Item>
          </Space>
        </Form>
      </Modal>
      <Drawer open={Boolean(editingId)} title={`执行集成员：${detail.data?.name ?? ''}`} width="min(560px, 100vw)" onClose={() => setEditingId(null)} destroyOnHidden
        extra={(
          <Button disabled={!selectedCaseIds.length} loading={saveMembers.isPending}
            onClick={() => saveMembers.mutate([...currentMembers, ...selectedCaseIds.map((id) => ({ case_id: id, include_children: false }))])}>
            加入当前所选 {selectedCaseIds.length} 条
          </Button>
        )}>
        <Typography.Paragraph type="secondary">目录成员按保存时的目录结构动态展开；用例只被引用不会复制。共 {detail.data?.case_count ?? 0} 条用例。</Typography.Paragraph>
        <List size="small" loading={detail.isFetching} dataSource={detail.data?.members ?? []}
          renderItem={(m, idx) => (
            <List.Item actions={[
              <Button key="rm" size="small" type="link" danger loading={saveMembers.isPending}
                onClick={() => saveMembers.mutate(currentMembers.filter((_, i) => i !== idx))}>移除</Button>,
            ]}>{m.label}</List.Item>
          )} />
      </Drawer>
    </Space>
  );
}
