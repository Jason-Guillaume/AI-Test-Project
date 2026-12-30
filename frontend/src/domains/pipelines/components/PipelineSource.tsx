import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Card, Form, Select } from 'antd';
import { pipelinesApi } from '../api/pipelinesApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { GitRepoOut, PipelineOut } from '@/shared/api/types';
import { ErrorState } from '@/shared/components/StateViews';

export function PipelineSource({ projectId, pipeline, workspaces }: {
  projectId: number; pipeline: PipelineOut; workspaces: GitRepoOut[];
}) {
  const { message } = App.useApp();
  const client = useQueryClient();
  const unbound = !pipeline.local_project_id && !pipeline.repository_id;
  const local = useQuery({
    queryKey: ['local-projects', projectId],
    queryFn: () => pipelinesApi.listLocalProjects(projectId),
  });
  const save = useMutation({
    mutationFn: ({ source }: { source: string }) => {
      const [kind, id] = source.split('/');
      return pipelinesApi.savePipeline(projectId, pipeline.id,
        kind === 'local' ? { local_project_id: Number(id) } : { repository_id: Number(id) });
    },
    onSuccess: async () => {
      await Promise.all([
        client.invalidateQueries({ queryKey: queryKeys.pipelines.list(projectId) }),
        client.invalidateQueries({ queryKey: ['project', projectId, 'pipelines-inventory'] }),
      ]);
      message.success('代码源已绑定，编排内容已保留');
    },
    onError: error => message.error(getErrorMessage(error)),
  });
  if (local.isError) return <ErrorState error={local.error} onRetry={local.refetch} />;
  const names = [
    local.data?.find(item => item.id === pipeline.local_project_id)?.name,
    workspaces.find(item => item.id === pipeline.repository_id)?.name,
  ].filter(Boolean);
  return (
    <Card size="small" title="代码源" loading={local.isPending}>
      {unbound && pipeline.status !== 'archived' ? (
        <Form layout="inline" onFinish={values => save.mutate(values)}>
          <Form.Item name="source" rules={[{ required: true, message: '请选择代码源' }]}>
            <Select aria-label="待绑定代码源" placeholder="选择本地项目或远端仓库" style={{ width: 230 }}
              showSearch optionFilterProp="label" notFoundContent="请先在页顶注册本地项目或登记远端仓库"
              options={[
                ...(local.data ?? []).map(p => ({ label: `本地 · ${p.name}`, value: `local/${p.id}` })),
                ...workspaces.map(p => ({ label: `远端 · ${p.name}`, value: `remote/${p.id}` })),
              ]} />
          </Form.Item>
          <Button type="primary" htmlType="submit" loading={save.isPending}>保存绑定</Button>
        </Form>
      ) : names.reverse().join('（优先检出） · ') || '暂无可用代码源'}
    </Card>
  );
}
