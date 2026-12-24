/**
 * 公开分享缺陷详情与修复反馈抽屉：按企业级缺陷单版式展示复现步骤、实际/预期对比与历史反馈，并支持直接提交反馈。
 */
import { useMutation } from '@tanstack/react-query';
import { Alert, App, Button, Card, Col, Drawer, Form, Input, Row, Select, Space, Tag, Typography } from 'antd';
import { useEffect } from 'react';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { DEFECT_CATEGORY_COLOR, DEFECT_CATEGORY_LABEL } from '@/domains/defects/constants/defectOptions';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { Schemas } from '@/shared/api/types';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

export type PublicDefectItem = Schemas['PublicSharedDefectItem'];

const WRITEBACK_TAG_MAP: Record<string, { color: string; label: string }> = {
  none: { color: 'default', label: '待反馈' },
  pending_review: { color: 'warning', label: '待测试审核' },
  applied: { color: 'success', label: '已回写' },
  rejected: { color: 'error', label: '已驳回' },
};

interface PublicDefectDetailDrawerProps {
  token: string;
  item: PublicDefectItem | null;
  requireReview: boolean;
  onClose: () => void;
  onFeedbackSubmitted: () => void;
}

export function PublicDefectDetailDrawer({
  token,
  item,
  requireReview,
  onClose,
  onFeedbackSubmitted,
}: PublicDefectDetailDrawerProps) {
  const { message } = App.useApp();
  const [form] = Form.useForm();

  useEffect(() => {
    if (!item) return;
    form.setFieldsValue({
      operator_name: item.submitted_by_name || '',
      proposed_status: (item.proposed_status as '已修复' | '待复测' | '已解决') || '已修复',
      fix_note: item.proposed_fix_note || '',
    });
  }, [item, form]);

  const feedbackMutation = useMutation({
    mutationFn: (v: { proposed_status: '已解决' | '待复测' | '已修复'; fix_note: string; operator_name: string }) =>
      defectsApi.submitPublicFeedback(token, item!.defect_id, {
        ...v,
        operator_name: v.operator_name.trim(),
        fix_note: v.fix_note.trim(),
        source: 'feishu_share_page',
      }),
    onSuccess: () => {
      message.success(requireReview ? '修复反馈已提交，等待测试人员审核后回写' : '修复反馈已提交并回写');
      onFeedbackSubmitted();
      onClose();
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const wb = WRITEBACK_TAG_MAP[item?.writeback_status ?? 'none'] ?? WRITEBACK_TAG_MAP.none;

  return (
    <Drawer
      width={760}
      open={Boolean(item)}
      onClose={onClose}
      destroyOnHidden
      title={
        item ? (
          <Space size={8} wrap>
            <Tag style={{ marginInlineEnd: 0, fontVariantNumeric: 'tabular-nums' }}>{item.defect_key}</Tag>
            <span>{item.title}</span>
          </Space>
        ) : (
          '缺陷详情'
        )
      }
    >
      {item && (
        <Space direction="vertical" size={16} style={{ width: '100%' }}>
          <Space wrap size={8}>
            <StatusTag value={item.severity} />
            <StatusTag value={item.priority} />
            <StatusTag value={item.status} />
            {item.category && (
              <Tag color={DEFECT_CATEGORY_COLOR[item.category] ?? 'default'}>
                {DEFECT_CATEGORY_LABEL[item.category] ?? item.category}
              </Tag>
            )}
            {item.module_name && <Tag>模块：{item.module_name}</Tag>}
            <Tag color={wb.color}>反馈：{wb.label}</Tag>
          </Space>

          <Card size="small" title="复现步骤">
            <Typography.Paragraph style={{ margin: 0, whiteSpace: 'pre-wrap' }}>
              {item.reproduction_steps || '暂无复现步骤'}
            </Typography.Paragraph>
          </Card>

          <Row gutter={12}>
            <Col xs={24} md={12}>
              <Card
                size="small"
                title="实际结果"
                style={{ borderLeft: '3px solid var(--ant-color-error, #ff4d4f)', height: '100%' }}
              >
                <Typography.Paragraph style={{ margin: 0, whiteSpace: 'pre-wrap' }}>
                  {item.actual_result || '未填写'}
                </Typography.Paragraph>
              </Card>
            </Col>
            <Col xs={24} md={12}>
              <Card
                size="small"
                title="预期结果"
                style={{ borderLeft: '3px solid var(--ant-color-success, #52c41a)', height: '100%' }}
              >
                <Typography.Paragraph style={{ margin: 0, whiteSpace: 'pre-wrap' }}>
                  {item.expected_result || '未填写'}
                </Typography.Paragraph>
              </Card>
            </Col>
          </Row>

          {item.writeback_status !== 'none' && (
            <Alert
              showIcon
              type={
                item.writeback_status === 'applied'
                  ? 'success'
                  : item.writeback_status === 'rejected'
                    ? 'error'
                    : 'warning'
              }
              message={`最新反馈：${wb.label}${item.proposed_status ? ` · 提议状态「${item.proposed_status}」` : ''}`}
              description={
                <Space direction="vertical" size={2}>
                  <span>{item.proposed_fix_note || '—'}</span>
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {item.submitted_by_name ? `提交人：${item.submitted_by_name}` : ''}
                    {item.submitted_at ? ` · ${formatDateTime(item.submitted_at)}` : ''}
                  </Typography.Text>
                </Space>
              }
            />
          )}

          <Card size="small" title="提交修复反馈">
            <Form form={form} layout="vertical" onFinish={(v) => feedbackMutation.mutate(v)}>
              <Row gutter={12}>
                <Col xs={24} sm={12}>
                  <Form.Item
                    name="operator_name"
                    label="处理人姓名"
                    rules={[{ required: true, message: '请输入处理人姓名' }]}
                  >
                    <Input placeholder="例如：张三" maxLength={120} />
                  </Form.Item>
                </Col>
                <Col xs={24} sm={12}>
                  <Form.Item name="proposed_status" label="建议状态" initialValue="已修复">
                    <Select
                      options={[
                        { value: '已修复', label: '已修复' },
                        { value: '待复测', label: '待复测' },
                        { value: '已解决', label: '已解决' },
                      ]}
                    />
                  </Form.Item>
                </Col>
              </Row>
              <Form.Item
                name="fix_note"
                label="修复说明"
                rules={[{ required: true, message: '请输入根因与修复说明' }]}
              >
                <Input.TextArea rows={3} maxLength={2000} showCount placeholder="说明根因、修复提交记录与自测结论" />
              </Form.Item>
              <Space style={{ width: '100%', justifyContent: 'flex-end' }}>
                <Button onClick={onClose}>关闭</Button>
                <Button type="primary" htmlType="submit" loading={feedbackMutation.isPending}>
                  提交反馈
                </Button>
              </Space>
            </Form>
          </Card>
        </Space>
      )}
    </Drawer>
  );
}
