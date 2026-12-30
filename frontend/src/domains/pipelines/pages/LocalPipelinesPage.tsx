/**
 * 原生本地流水线管理工作台（清单视图 + 单 URL ID 详情视图）：
 * - `/workspace/pipelines` 展示服务端筛选分页清单与真实项目汇总；
 * - `/workspace/pipelines/:pipelineId` 以单一 pipelineId 驱动详情、编排、调度、运行历史与报告投递；
 * - 切换项目时自动复位到清单视图，避免跨项目残留旧选中态。
 */
import { FolderAddOutlined, FolderOpenOutlined, PlusOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Space } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { pipelinesApi } from '@/domains/pipelines/api/pipelinesApi';
import { JobLogDrawer } from '@/domains/pipelines/components/JobLogDrawer';
import {
  PipelineCreateModal,
  type PipelineModalMode,
} from '@/domains/pipelines/components/PipelineCreateModal';
import { PipelineDetailView } from '@/domains/pipelines/components/PipelineDetailView';
import { PipelineInventoryView } from '@/domains/pipelines/components/PipelineInventoryView';
import { queryKeys } from '@/shared/api/queryKeys';
import { PageHeader } from '@/shared/components/PageHeader';
import { ErrorState, LoadingState, ProjectRequiredState } from '@/shared/components/StateViews';
import { useWorkspace } from '@/shared/workspace/WorkspaceContext';

export function LocalPipelinesPage() {
  const navigate = useNavigate();
  const { pipelineId: pipelineIdParam } = useParams<{ pipelineId?: string }>();
  const [searchParams] = useSearchParams();
  const listParams = new URLSearchParams(searchParams);
  for (const key of ['tab', 'runPage', 'runSize', 'runStatus', 'runQuery']) listParams.delete(key);
  const listPath = '/workspace/pipelines';
  const { projectId } = useWorkspace();

  const [modalMode, setModalMode] = useState<PipelineModalMode>(null);
  const [runId, setRunId] = useState<number>();
  const prevProjectRef = useRef<number | null>(projectId);

  const parsedPipelineId = pipelineIdParam ? Number(pipelineIdParam) : undefined;
  const activePipelineId = parsedPipelineId && Number.isFinite(parsedPipelineId) ? parsedPipelineId : undefined;
  const tab = searchParams.get('tab') || '';
  const initialTab = ['overview', 'workflow', 'schedule', 'runs', 'delivery'].includes(tab) ? tab : 'overview';

  // 切换项目时立即清除旧流水线选中与日志抽屉
  useEffect(() => {
    if (prevProjectRef.current !== null && prevProjectRef.current !== projectId) {
      setRunId(undefined);
      if (activePipelineId) {
        navigate('/workspace/pipelines', { replace: true });
      }
    }
    prevProjectRef.current = projectId;
  }, [projectId, activePipelineId, navigate]);

  const localProjectsQuery = useQuery({
    queryKey: ['local-projects', projectId ?? 0],
    queryFn: () => pipelinesApi.listLocalProjects(projectId!),
    enabled: Boolean(projectId && (modalMode === 'pipeline')),
  });
  const workspacesQuery = useQuery({
    queryKey: queryKeys.pipelines.repos(projectId ?? 0),
    queryFn: () => pipelinesApi.listWorkspaces(projectId!),
    enabled: Boolean(projectId),
  });
  const environmentsQuery = useQuery({
    queryKey: ['project-environments', projectId ?? 0],
    queryFn: () => pipelinesApi.listEnvironments(projectId!),
    enabled: Boolean(projectId),
  });
  const channelsQuery = useQuery({
    queryKey: ['notification-channels', projectId ?? 0],
    queryFn: () => pipelinesApi.listNotificationChannels(projectId!),
    enabled: Boolean(projectId && (modalMode === 'pipeline' || initialTab === 'delivery')),
  });
  const latest = useQuery({
    queryKey: ['project', projectId ?? 0, 'pipeline-runs', activePipelineId, 'latest'],
    queryFn: () => pipelinesApi.listRunsPaged(projectId!, { pipeline_id: activePipelineId!, page: 1, page_size: 1 }),
    enabled: Boolean(projectId && activePipelineId && initialTab === 'overview'),
    staleTime: 0,
    refetchInterval: q => ['queued', 'running'].includes(q.state.data?.items?.[0]?.status ?? '') ? 2000 : false,
  });
  const pipelinesQuery = useQuery({
    queryKey: [...queryKeys.pipelines.list(projectId ?? 0), activePipelineId],
    queryFn: () => pipelinesApi.getPipeline(projectId!, activePipelineId!),
    enabled: Boolean(projectId && activePipelineId),
  });

  if (!projectId) return <ProjectRequiredState />;

  const activePipeline = activePipelineId
    ? pipelinesQuery.data ?? null
    : null;

  return (
    <div className="atp-page-shell">
      <PageHeader
        title="本地流水线"
        subtitle="Codeup/本地仓库受控拉取、定时 CI 调度、DAG/YAML 编排、真实 Allure 2 在线报告与飞书卡片投递"
        extra={
          <Space wrap>
            <Button icon={<FolderAddOutlined />} onClick={() => setModalMode('local_project')}>
              注册本地项目
            </Button>
            <Button icon={<FolderOpenOutlined />} onClick={() => setModalMode('workspace')}>
              登记远端仓库
            </Button>
            <Button type="primary" icon={<PlusOutlined />} onClick={() => setModalMode('pipeline')}>
              新建流水线
            </Button>
          </Space>
        }
      />

      {activePipelineId ? (
        pipelinesQuery.isPending ? (
          <LoadingState tip="正在加载流水线详情..." />
        ) : pipelinesQuery.isError ? (
          <><ErrorState error={pipelinesQuery.error} onRetry={pipelinesQuery.refetch} />
            <Button onClick={() => navigate(listPath)}>返回流水线清单</Button></>
        ) : (
          <PipelineDetailView
            key={activePipelineId}
            projectId={projectId}
            pipelineId={activePipelineId}
            pipeline={activePipeline}
            latest={latest}
            initialTab={initialTab}
            workspaces={workspacesQuery.data ?? []}
            environments={environmentsQuery.data ?? []}
            channels={channelsQuery.data ?? []}
            onBack={() => navigate({ pathname: listPath, search: listParams.toString() })}
            onSelectPipeline={(id) => navigate(`/workspace/pipelines/${id}`)}
            onOpenRun={setRunId}
          />
        )
      ) : (
        <PipelineInventoryView
          projectId={projectId}
          workspaces={workspacesQuery.data ?? []}
          environments={environmentsQuery.data ?? []}
          onOpenDetail={(id, tab) => {
            if (tab) listParams.set('tab', tab);
            navigate({ pathname: `${listPath}/${id}`, search: listParams.toString() });
          }}
          onOpenRun={setRunId}
        />
      )}

      <PipelineCreateModal
        projectId={projectId}
        mode={modalMode}
        yamlConfig=""
        workspaces={workspacesQuery.data ?? []}
        localProjects={localProjectsQuery.data ?? []}
        channels={channelsQuery.data ?? []}
        onClose={() => setModalMode(null)}
      />

      {runId ? <JobLogDrawer projectId={projectId} runId={runId} onClose={() => setRunId(undefined)} /> : null}
    </div>
  );
}
