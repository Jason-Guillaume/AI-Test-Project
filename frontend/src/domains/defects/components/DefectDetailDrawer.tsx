/**
 * 缺陷详情抽屉：展示完整复现信息、状态流转、修复记录与实时评论时间线。
 */
import { SendOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Descriptions, Drawer, Input, List, Select, Space, Tag, Typography } from 'antd';
import { useState } from 'react';
import { defectsApi } from '@/domains/defects/api/defectsApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { DefectOut } from '@/shared/api/types';
import { StatusTag } from '@/shared/components/StatusTag';
import { formatDateTime } from '@/shared/lib/formatters';

type DefectStatus = '待确认' | '已确认' | '处理中' | '待复测' | '已修复' | '已关闭' | '已拒绝' | '重新打开';

const STATUS_OPTIONS: Array<{ value: DefectStatus; label: string }> = [
  { value: '待确认', label: '待确认' },
  { value: '已确认', label: '已确认' },
  { value: '处理中', label: '处理中' },
  { value: '待复测', label: '待复测' },
  { value: '已修复', label: '已修复' },
  { value: '已关闭', label: '已关闭' },
  { value: '已拒绝', label: '已拒绝' },
  { value: '重新打开', label: '重新打开' },
];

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
  const [commentText, setCommentText] = useState('');

  const commentsQuery = useQuery({
    queryKey: queryKeys.defects.comments(projectId, defect?.id ?? 0),
    queryFn: () => defectsApi.listComments(projectId, defect!.id),
    enabled: Boolean(defect),
  });

  const statusMutation = useMutation({
    mutationFn: (status: DefectStatus) => defectsApi.update(projectId, defect!.id, { status }),
    onSuccess: () => {
      message.success('缺陷状态已更新');
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'defects'] });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  const commentMutation = useMutation({
    mutationFn: () => defectsApi.addComment(projectId, defect!.id, commentText.trim()),
    onSuccess: () => {
      setCommentText('');
      message.success('评论已发布');
      void queryClient.invalidateQueries({ queryKey: queryKeys.defects.comments(projectId, defect!.id) });
    },
    onError: (e) => message.error(getErrorMessage(e)),
  });

  return (
    <Drawer
      title={defect ? `${defect.defect_key} · ${defect.title}` : '缺陷详情'}
      open={Boolean(defect)}
      onClose={onClose}
      width={680}
    >
      {defect ? (
        <Space direction="vertical" style={{ width: '100%' }} size={16}>
          <Space align="center" style={{ justifyContent: 'space-between', width: '100%' }}>
            <Space>
              <StatusTag value={defect.severity} />
              <StatusTag value={defect.priority} />
              <Tag>{defect.category}</Tag>
            </Space>
            <Select
              size="small"
              value={defect.status as DefectStatus}
              style={{ width: 130 }}
              options={STATUS_OPTIONS}
              loading={statusMutation.isPending}
              onChange={(val) => statusMutation.mutate(val as DefectStatus)}
            />
          </Space>

          <Descriptions bordered size="small" column={1}>
            <Descriptions.Item label="复现步骤">{defect.reproduction_steps || '-'}</Descriptions.Item>
            <Descriptions.Item label="实际结果">{defect.actual_result || '-'}</Descriptions.Item>
            <Descriptions.Item label="预期结果">{defect.expected_result || '-'}</Descriptions.Item>
            <Descriptions.Item label="修复记录">{defect.fix_record || '-'}</Descriptions.Item>
            <Descriptions.Item label="创建时间">{formatDateTime(defect.created_at)}</Descriptions.Item>
          </Descriptions>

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
                    <Typography.Text type="secondary" style={{ fontSize: 11.5 }}>
                      {formatDateTime(item.created_at)}
                    </Typography.Text>
                  </Space>
                </List.Item>
              )}
            />
            <Space.Compact style={{ width: '100%', marginTop: 10 }}>
              <Input
                placeholder="输入处理进展或验证备注..."
                value={commentText}
                onChange={(e) => setCommentText(e.target.value)}
                onPressEnter={() => {
                  if (commentText.trim()) commentMutation.mutate();
                }}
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
      ) : null}
    </Drawer>
  );
}
