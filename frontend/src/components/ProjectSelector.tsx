/**
 * 项目上下文选择器组件（供所有项目级 P2-P3 页面复用）。
 */
import { useQuery } from '@tanstack/react-query';
import { Select, Space, Typography } from 'antd';
import { useEffect } from 'react';
import { projectsApi } from '@/api/endpoints';

export function ProjectSelector({
  value,
  onChange,
}: {
  value: number | null;
  onChange: (projectId: number | null) => void;
}) {
  const query = useQuery({
    queryKey: ['projects', 'selector'],
    queryFn: () => projectsApi.list({ page: 1, page_size: 100 }),
  });

  useEffect(() => {
    if (value === null && query.data?.items?.length) {
      onChange(query.data.items[0].id);
    }
  }, [value, query.data, onChange]);

  return (
    <Space>
      <Typography.Text strong>当前项目：</Typography.Text>
      <Select
        style={{ width: 260 }}
        placeholder="请先创建并选择项目"
        loading={query.isPending}
        value={value ?? undefined}
        onChange={(v) => onChange(v)}
        options={(query.data?.items || []).map((p) => ({
          label: `${p.name} (${p.key})`,
          value: p.id,
        }))}
      />
    </Space>
  );
}
