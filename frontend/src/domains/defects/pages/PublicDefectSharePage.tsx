/**
 * 缺陷公开分享页面（免登录访问 /share/defects/:token）：支持查看分享缺陷并提交修复反馈。
 */
import { useMutation, useQuery } from '@tanstack/react-query';
import { App, Button, Card, Form, Input, Modal, Select, Space, Table, Tag, Typography } from 'antd';
import { useState } from 'react';
import { useParams } from 'react-router-dom';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import { ErrorState, LoadingState } from '@/shared/components/StateViews';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

export function PublicDefectSharePage() {
  const { token = '' } = useParams();
  const { message } = App.useApp();
  const [feedbackDefectId, setFeedbackDefectId] = useState<number | null>(null);
  const [form] = Form.useForm();

  const shareQuery = useQuery({
    queryKey: queryKeys.defects.publicShare(token),
    queryFn: () => defectsApi.getPublicShare(token),
    enabled: Boolean(token),
  });

  const feedbackMutation = useMutation({
    mutationFn: (v: { proposed_status: '已解决' | '待复测' | '已修复'; fix_note: string; operator_name: string }) =>
      defectsApi.submitPublicFeedback(token, feedbackDefectId!, { ...v, source: 'public_web' }),
    onSuccess: () => {
      message.success('修复反馈已提交，等待测试人员审核回写');
      setFeedbackDefectId(null);
      form.resetFields();
      void shareQuery.refetch();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  if (shareQuery.isPending) return <LoadingState tip="正在加载公开分享缺陷..." fullHeight />;
  if (shareQuery.isError) return <ErrorState error={shareQuery.error} title="分享链接无效或已过期" />;

  const data = shareQuery.data;

  return (
    <div style={{ maxWidth: 1060, margin: '24px auto', padding: '0 16px' }}>
      <Card>
        <Space direction="vertical" style={{ width: '100%' }} size={14}>
          <Space style={{ justifyContent: 'space-between', width: '100%' }} wrap>
            <div>
              <Typography.Title level={4} style={{ margin: 0 }}>
                {data.title}
              </Typography.Title>
              <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>
                有效期至：{formatDateTime(data.expires_at)} · 共 {data.items.length} 条缺陷
              </Typography.Text>
            </div>
            <Tag color="blue">{data.require_review_before_writeback ? '反馈需测试审核后回写' : '反馈即时回写'}</Tag>
          </Space>

          <Table
            size="small"
            rowKey="share_item_id"
            pagination={false}
            dataSource={data.items}
            columns={[
              { title: '编号', dataIndex: 'defect_key', width: 110, render: (v: string) => <Tag>{v}</Tag> },
              { title: '标题', dataIndex: 'title' },
              { title: '严重度', dataIndex: 'severity', width: 85, render: (v: string) => <StatusTag value={v} /> },
              { title: '当前状态', dataIndex: 'status', width: 95, render: (v: string) => <StatusTag value={v} /> },
              { title: '反馈状态', dataIndex: 'writeback_status', width: 100, render: (v: string) => <Tag>{v}</Tag> },
              {
                title: '操作',
                width: 110,
                render: (_, r) => (
                  <Button size="small" type="primary" ghost onClick={() => setFeedbackDefectId(r.defect_id)}>
                    提交修复反馈
                  </Button>
                ),
              },
            ]}
          />
        </Space>
      </Card>

      <Modal
        title="提交缺陷修复反馈"
        open={feedbackDefectId !== null}
        onCancel={() => setFeedbackDefectId(null)}
        onOk={() => form.submit()}
        confirmLoading={feedbackMutation.isPending}
        destroyOnHidden
      >
        <Form form={form} layout="vertical" onFinish={(v) => feedbackMutation.mutate(v)}>
          <Form.Item name="operator_name" label="处理人姓名" rules={[{ required: true, message: '请输入姓名' }]}>
            <Input placeholder="例如：张三" />
          </Form.Item>
          <Form.Item name="proposed_status" label="建议状态" initialValue="已修复">
            <Select
              options={[
                { value: '已修复', label: '已修复' },
                { value: '待复测', label: '待复测' },
                { value: '已解决', label: '已解决' },
              ]}
            />
          </Form.Item>
          <Form.Item name="fix_note" label="修复说明" rules={[{ required: true, message: '请输入修复说明' }]}>
            <Input.TextArea rows={3} placeholder="说明根因、修复提交记录及自测结论" />
          </Form.Item>
        </Form>
      </Modal>
    </div>
  );
}
