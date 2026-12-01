import { BellOutlined } from '@ant-design/icons';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Badge, Button, List, Popover, Typography } from 'antd';
import { useState } from 'react';
import type { components } from '@/api/schema';
import { getErrorMessage, httpClient } from '@/shared/api/httpClient';
import type { Paginated } from '@/shared/api/types';

type Notification = components['schemas']['NotificationOut'];
type Summary = components['schemas']['NotificationSummaryOut'];

export function NotificationsMenu({ userId }: { userId?: number }) {
  const [open, setOpen] = useState(false);
  const queryClient = useQueryClient();
  const key = ['notifications', userId] as const;
  const summary = useQuery({
    queryKey: [...key, 'summary'],
    queryFn: () => httpClient.get<Summary>('/notifications/summary').then((r) => r.data),
    enabled: Boolean(userId),
  });
  const notifications = useQuery({
    queryKey: [...key, 'recent'],
    queryFn: () => httpClient.get<Paginated<Notification>>('/notifications', { params: { page_size: 8 } })
      .then((r) => r.data.items),
    enabled: open && Boolean(userId),
  });
  const markRead = useMutation({
    mutationFn: (id: number) => httpClient.post(`/notifications/${id}/read`),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: key }),
  });

  return (
    <Popover
      trigger="click"
      placement="bottomRight"
      title="站内通知"
      open={open}
      onOpenChange={setOpen}
      content={
        <div className="atp-notifications">
          {notifications.isError ? (
            <Alert type="error" message="通知加载失败" action={
              <Button size="small" onClick={() => void notifications.refetch()}>重试</Button>
            } />
          ) : (
            <List
              size="small" loading={notifications.isPending} dataSource={notifications.data ?? []}
              locale={{ emptyText: '暂无通知' }}
              renderItem={(item) => (
                <List.Item actions={item.is_read ? undefined : [
                  <Button key="read" type="link" size="small" loading={markRead.isPending && markRead.variables === item.id}
                    disabled={markRead.isPending} onClick={() => markRead.mutate(item.id)}>标为已读</Button>,
                ]}>
                  <List.Item.Meta title={item.title} description={item.content} />
                </List.Item>
              )}
            />
          )}
          {markRead.isError && <Typography.Text type="danger">{getErrorMessage(markRead.error)}</Typography.Text>}
        </div>
      }
    >
      <Badge count={summary.data?.unread_count} size="small" offset={[-3, 3]}>
        <Button type="text" aria-label="站内通知" icon={<BellOutlined />} />
      </Badge>
    </Popover>
  );
}
