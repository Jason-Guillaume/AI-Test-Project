/**
 * 飞书缺陷匿名受控分享页：仅凭高强度可撤销/可过期令牌展示授权缺陷，支持开发提交修复提案。
 */
import { useQuery } from '@tanstack/react-query';
import { App, Button, Card, Form, Input, Select, Space, Tag, Typography } from 'antd';
import { useState } from 'react';
import { useParams } from 'react-router-dom';
import { getErrorMessage } from '@/api/client';
import { defectsApi } from '@/api/testing';
import { ErrorView, LoadingView } from '@/components/StatusView';

export function PublicDefectSharePage() {
  const { token } = useParams<{ token: string }>();
  const { message } = App.useApp();
  const [submittingId, setSubmittingId] = useState<number | null>(null);

  const query = useQuery({
    queryKey: ['public-defect-share', token],
    queryFn: () => defectsApi.getPublicShare(token!),
    enabled: Boolean(token),
  });

  if (query.isPending) return <LoadingView tip="正在加载受控缺陷分享..." />;
  if (query.isError) return <ErrorView error={query.error} onRetry={() => void query.refetch()} />;

  const batch = query.data;

  return (
    <div style={{ maxWidth: 960, margin: '24px auto', padding: '0 16px' }}>
      <Card style={{ marginBottom: 16 }}>
        <Typography.Title level={4} style={{ marginBottom: 4 }}>
          {batch.title}
        </Typography.Title>
        <Typography.Text type="secondary">
          受控匿名分享视图（仅包含授权缺陷安全字段；提交结果将记录来源并
          {batch.require_review_before_writeback ? '等待测试人员审核回写' : '按授权策略回写'}）
        </Typography.Text>
      </Card>

      <Space direction="vertical" style={{ width: '100%' }} size="middle">
        {batch.items.map((item: {
          defect_id: number;
          defect_key: string;
          title: string;
          severity: string;
          status: string;
          reproduction_steps: string;
          writeback_status: string;
        }) => (
          <Card
            key={item.defect_id}
            title={
              <Space>
                <Tag color="purple">{item.defect_key}</Tag>
                <span>{item.title}</span>
              </Space>
            }
            extra={
              <Space>
                <Tag color="red">{item.severity}</Tag>
                <Tag color="blue">{item.status}</Tag>
                <Tag>{item.writeback_status}</Tag>
              </Space>
            }
          >
            <Typography.Paragraph type="secondary">
              复现步骤：{item.reproduction_steps || '未填写'}
            </Typography.Paragraph>
            <Form
              layout="inline"
              onFinish={async (v) => {
                setSubmittingId(item.defect_id);
                try {
                  await defectsApi.submitPublicFeedback(token!, item.defect_id, {
                    proposed_status: v.proposed_status as string,
                    fix_note: v.fix_note as string,
                    operator_name: v.operator_name as string,
                  });
                  message.success('处理结果已提交');
                  void query.refetch();
                } catch (err) {
                  message.error(getErrorMessage(err));
                } finally {
                  setSubmittingId(null);
                }
              }}
            >
              <Form.Item name="operator_name" rules={[{ required: true, message: '请输入处理人' }]}>
                <Input placeholder="处理人姓名" style={{ width: 130 }} />
              </Form.Item>
              <Form.Item name="proposed_status" initialValue="已修复">
                <Select
                  style={{ width: 110 }}
                  options={[
                    { label: '处理中', value: '处理中' },
                    { label: '已修复', value: '已修复' },
                    { label: '已拒绝', value: '已拒绝' },
                  ]}
                />
              </Form.Item>
              <Form.Item name="fix_note" rules={[{ required: true, message: '请输入修复说明' }]}>
                <Input placeholder="修复说明 / Commit" style={{ width: 260 }} />
              </Form.Item>
              <Button type="primary" htmlType="submit" loading={submittingId === item.defect_id}>
                提交处理结果
              </Button>
            </Form>
          </Card>
        ))}
      </Space>
    </div>
  );
}
