/**
 * 缺陷详情抽屉：支持全字段在线编辑、状态实时同步流转、修复记录与协作评论时间线。
 */
import { EditOutlined, SendOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Descriptions, Drawer, Form, Input, List, Select, Space, Tag, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { DefectOut, Schemas } from '@/shared/api/types';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

type DefectStatus = NonNullable<Schemas['DefectUpdate']['status']>;

const STATUS_OPTIONS: Array<{ value: DefectStatus; label: string }> = [
  '待确认', '已确认', '处理中', '待复测', '已修复', '已关闭', '已拒绝', '重新打开',
].map((s) => ({ value: s as DefectStatus, label: s }));

export function DefectDetailDrawer({
  projectId,
  defect,
  onClose,
}: {
  projectId: number;
  defect: DefectOut | null;
  onClose: () => void;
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
            <Button size="small" icon={<EditOutlined />} onClick={() => { form.setFieldsValue(current); setEditing(true); }}>
              编辑缺陷
            </Button>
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
              <Tag>{current.category}</Tag>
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
                <Form.Item name="category" label="类型" style={{ width: 130 }}>
                  <Select options={['functional', 'api', 'ui', 'security', 'performance'].map((v) => ({ value: v, label: v }))} />
                </Form.Item>
                <Form.Item name="severity" label="严重度" style={{ width: 115 }}>
                  <Select options={['critical', 'high', 'medium', 'low'].map((v) => ({ value: v, label: v }))} />
                </Form.Item>
                <Form.Item name="priority" label="优先级" style={{ width: 95 }}>
                  <Select options={['P0', 'P1', 'P2', 'P3'].map((v) => ({ value: v, label: v }))} />
                </Form.Item>
              </Space>
              <Form.Item name="reproduction_steps" label="复现步骤"><Input.TextArea rows={3} /></Form.Item>
              <Form.Item name="actual_result" label="实际结果"><Input.TextArea rows={2} /></Form.Item>
              <Form.Item name="expected_result" label="预期结果"><Input.TextArea rows={2} /></Form.Item>
              <Form.Item name="fix_record" label="修复记录"><Input.TextArea rows={2} /></Form.Item>
            </Form>
          ) : (
            <Descriptions bordered size="small" column={1}>
              <Descriptions.Item label="所属模块">{current.module_name || '—'}</Descriptions.Item>
              <Descriptions.Item label="复现步骤">{current.reproduction_steps || '—'}</Descriptions.Item>
              <Descriptions.Item label="实际结果">{current.actual_result || '—'}</Descriptions.Item>
              <Descriptions.Item label="预期结果">{current.expected_result || '—'}</Descriptions.Item>
              <Descriptions.Item label="修复记录">{current.fix_record || '—'}</Descriptions.Item>
              <Descriptions.Item label="创建时间">{formatDateTime(current.created_at)}</Descriptions.Item>
            </Descriptions>
          )}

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
