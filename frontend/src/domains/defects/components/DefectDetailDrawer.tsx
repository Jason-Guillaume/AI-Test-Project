/**
 * 缺陷详情抽屉：支持全字段在线编辑、状态实时同步流转、修复记录与协作评论时间线。
 */
import { EditOutlined, SendOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Descriptions, Drawer, Form, Input, List, Select, Space, Tag, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { DefectAttachmentsPanel } from '@/domains/defects/components/DefectAttachmentsPanel';
import {
  DEFECT_CATEGORY_COLOR,
  DEFECT_CATEGORY_LABEL,
  DEFECT_CATEGORY_OPTIONS,
  DEFECT_PRIORITY_OPTIONS,
  DEFECT_SEVERITY_OPTIONS,
  DEFECT_STATUSES,
} from '@/domains/defects/constants/defectOptions';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { DefectOut, Schemas } from '@/shared/api/types';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

type DefectStatus = NonNullable<Schemas['DefectUpdate']['status']>;

const STATUS_OPTIONS: Array<{ value: DefectStatus; label: string }> = DEFECT_STATUSES.map((s) => ({
  value: s as DefectStatus,
  label: s,
}));

export function DefectDetailDrawer({
  projectId,
  defect,
  onClose,
  onShareDefect,
}: {
  projectId: number;
  defect: DefectOut | null;
  onClose: () => void;
  onShareDefect?: (defectId: number) => void;
}) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [form] = Form.useForm();
  const [editing, setEditing] = useState(false);
  const [localDefect, setLocalDefect] = useState<DefectOut | null>(defect);
  const [commentText, setCommentText] = useState('');

  useEffect(() => {
    setLocalDefect(defect);
    setEditing(false);
    if (defect) {
      form.setFieldsValue(defect);
    }
  }, [defect, form]);

  const current = localDefect;

  const commentsQuery = useQuery({
    queryKey: queryKeys.defects.comments(projectId, current?.id ?? 0),
    queryFn: () => defectsApi.listComments(projectId, current!.id),
    enabled: Boolean(current),
  });

  const updateMutation = useMutation({
    mutationFn: (patch: Schemas['DefectUpdate']) => defectsApi.update(projectId, current!.id, patch),
    onSuccess: (updated) => {
      setLocalDefect(updated);
      setEditing(false);
      message.success('缺陷已更新');
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'defects'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const commentMutation = useMutation({
    mutationFn: () => defectsApi.addComment(projectId, current!.id, commentText.trim()),
    onSuccess: () => {
      setCommentText('');
      message.success('评论已发布');
      void queryClient.invalidateQueries({ queryKey: queryKeys.defects.comments(projectId, current!.id) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Drawer
      title={current ? `${current.defect_key} · ${current.title}` : '缺陷详情'}
      open={Boolean(current)}
      onClose={onClose}
      width={700}
      destroyOnHidden
      extra={
        current && (
          editing ? (
            <Space>
              <Button size="small" onClick={() => setEditing(false)}>取消</Button>
              <Button size="small" type="primary" loading={updateMutation.isPending} onClick={() => form.submit()}>保存</Button>
            </Space>
          ) : (
            <Space>
              {onShareDefect && (
                <Button size="small" icon={<SendOutlined />} onClick={() => onShareDefect(current.id)}>
                  推送飞书
                </Button>
              )}
              <Button size="small" icon={<EditOutlined />} onClick={() => { form.setFieldsValue(current); setEditing(true); }}>
                编辑缺陷
              </Button>
            </Space>
          )
        )
      }
    >
      {current && (
        <Space direction="vertical" style={{ width: '100%' }} size={16}>
          <Space align="center" style={{ justifyContent: 'space-between', width: '100%' }}>
            <Space>
              <StatusTag value={current.severity} />
              <StatusTag value={current.priority} />
              <Tag color={DEFECT_CATEGORY_COLOR[current.category] ?? 'default'}>
                {DEFECT_CATEGORY_LABEL[current.category] ?? current.category}
              </Tag>
            </Space>
            <Select
              size="small"
              value={current.status as DefectStatus}
              style={{ width: 130 }}
              options={STATUS_OPTIONS}
              loading={updateMutation.isPending}
              onChange={(val) => updateMutation.mutate({ status: val as DefectStatus })}
            />
          </Space>

          {editing ? (
            <Form form={form} layout="vertical" size="small" onFinish={(v) => updateMutation.mutate(v)}>
              <Form.Item name="title" label="标题" rules={[{ required: true, message: '请输入缺陷标题' }]}><Input /></Form.Item>
              <Space wrap size={12}>
                <Form.Item name="module_name" label="模块" style={{ width: 180 }}><Input /></Form.Item>
                <Form.Item name="category" label="缺陷归类" style={{ width: 130 }}>
                  <Select options={DEFECT_CATEGORY_OPTIONS.map(({ value, label }) => ({ value, label }))} />
                </Form.Item>
                <Form.Item name="severity" label="严重度" style={{ width: 115 }}>
                  <Select options={DEFECT_SEVERITY_OPTIONS} />
                </Form.Item>
                <Form.Item name="priority" label="优先级" style={{ width: 120 }}>
                  <Select options={DEFECT_PRIORITY_OPTIONS} />
                </Form.Item>
              </Space>
              <Form.Item name="reproduction_steps" label="复现步骤"><Input.TextArea rows={3} /></Form.Item>
              <Form.Item name="actual_result" label="实际结果"><Input.TextArea rows={2} /></Form.Item>
              <Form.Item name="expected_result" label="预期结果"><Input.TextArea rows={2} /></Form.Item>
              <Form.Item name="root_cause" label="原因记录（选填）"><Input.TextArea rows={2} placeholder="选填：记录缺陷根因或触发条件" /></Form.Item>
              <Form.Item name="fix_record" label="修复记录"><Input.TextArea rows={2} /></Form.Item>
            </Form>
          ) : (
            <Descriptions bordered size="small" column={1}>
              <Descriptions.Item label="所属模块">{current.module_name || '—'}</Descriptions.Item>
              <Descriptions.Item label="复现步骤">
                <span style={{ whiteSpace: 'pre-wrap' }}>{current.reproduction_steps || '—'}</span>
              </Descriptions.Item>
              <Descriptions.Item label="实际结果">
                <span style={{ whiteSpace: 'pre-wrap' }}>{current.actual_result || '—'}</span>
              </Descriptions.Item>
              <Descriptions.Item label="预期结果">
                <span style={{ whiteSpace: 'pre-wrap' }}>{current.expected_result || '—'}</span>
              </Descriptions.Item>
              <Descriptions.Item label="原因记录">
                <span style={{ whiteSpace: 'pre-wrap' }}>{current.root_cause || '—'}</span>
              </Descriptions.Item>
              {current.api_evidence && Object.keys(current.api_evidence).length > 0 && (
                <Descriptions.Item label="接口证据">
                  <pre style={{ margin: 0, maxHeight: 220, overflow: 'auto', fontSize: 12 }}>
                    {JSON.stringify(current.api_evidence, null, 2)}
                  </pre>
                </Descriptions.Item>
              )}
              <Descriptions.Item label="修复记录">{current.fix_record || '—'}</Descriptions.Item>
              <Descriptions.Item label="创建时间">{formatDateTime(current.created_at)}</Descriptions.Item>
            </Descriptions>
          )}

          <DefectAttachmentsPanel projectId={projectId} defectId={current.id} />

          <div>
            <Typography.Text strong style={{ display: 'block', marginBottom: 8 }}>
              协作评论 ({commentsQuery.data?.length ?? 0})
            </Typography.Text>
            <List
              size="small"
              bordered
              loading={commentsQuery.isFetching}
              dataSource={commentsQuery.data ?? []}
              locale={{ emptyText: '暂无评论' }}
              renderItem={(item) => (
                <List.Item>
                  <Space direction="vertical" size={2} style={{ width: '100%' }}>
                    <Typography.Text style={{ fontSize: 13 }}>{item.content}</Typography.Text>
                    <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>{formatDateTime(item.created_at)}</Typography.Text>
                  </Space>
                </List.Item>
              )}
            />
            <Space.Compact style={{ width: '100%', marginTop: 10 }}>
              <Input
                placeholder="输入处理进展或验证备注..."
                value={commentText}
                onChange={(e) => setCommentText(e.target.value)}
                onPressEnter={() => { if (commentText.trim()) commentMutation.mutate(); }}
              />
              <Button
                type="primary"
                icon={<SendOutlined />}
                disabled={!commentText.trim()}
                loading={commentMutation.isPending}
                onClick={() => commentMutation.mutate()}
              >
                发送
              </Button>
            </Space.Compact>
          </div>
        </Space>
      )}
    </Drawer>
  );
}
