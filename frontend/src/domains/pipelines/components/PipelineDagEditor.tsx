/**
 * 单流水线 DAG / YAML 定义编辑器：由外部 URL 唯一指定的 pipeline 驱动，不再内置独立选择器导致状态分裂。
 * 支持校验并预览依赖图、未保存脏状态提示、当前/已发布版本对比，以及归档态只读保护。
 */
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Background, Controls, MiniMap, ReactFlow, type Edge, type Node } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { Alert, App, Button, Card, Space, Tag } from 'antd';
import { useState } from 'react';
import { pipelinesApi } from '../api/pipelinesApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { PipelineOut, Schemas } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { EmptyState } from '@/shared/components/StateViews';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

function buildDiagram(layers: string[][], definition: Record<string, unknown>) {
  const nodes: Node[] = layers.flatMap((layer, column) =>
    layer.map((id, row) => ({
      id,
      position: { x: column * 240, y: row * 110 },
      data: { label: id },
      style: { color: 'var(--atp-text)', background: 'var(--atp-surface)', borderColor: 'var(--atp-borderStrong)' },
    })),
  );
  const edges: Edge[] = Array.isArray(definition.steps)
    ? definition.steps.flatMap((step) => {
        if (!step || typeof step !== 'object' || typeof step.id !== 'string' || !Array.isArray(step.depends_on)) return [];
        return step.depends_on
          .filter((source: unknown): source is string => typeof source === 'string')
          .map((source: string) => ({ id: `${source}-${step.id}`, source, target: step.id }));
      })
    : [];
  return { nodes, edges };
}

interface PipelineDagEditorProps {
  projectId: number;
  pipeline: PipelineOut;
  onDirtyChange?: (dirty: boolean) => void;
}

export function PipelineDagEditor({ projectId, pipeline, onDirtyChange }: PipelineDagEditorProps) {
  const { message } = App.useApp();
  const client = useQueryClient();
  const archived = pipeline.status === 'archived';
  const format = pipeline.definition_format ?? 'yaml';
  const [text, setText] = useState(() =>
    format === 'json' ? safeJsonStringify(pipeline.definition_json) : pipeline.definition_yaml ?? '',
  );
  const [validated, setValidated] = useState<Schemas['PipelineValidateResponse']>();
  const [dirty, setDirty] = useState(false);

  const json = format === 'json' ? safeJsonParse<Record<string, unknown>>(text) : null;
  const definition = {
    definition_format: format,
    definition_yaml: format === 'json' ? '' : text,
    definition_json: json?.ok ? json.data : {},
  };

  const sync = async () => {
    await client.invalidateQueries({ queryKey: queryKeys.pipelines.list(projectId) });
    await client.invalidateQueries({ queryKey: ['project', projectId, 'pipelines-inventory'] });
  };

  const validate = useMutation({
    mutationFn: () => pipelinesApi.validate(projectId, definition),
    onSuccess: setValidated,
    onError: (error) => message.error(getErrorMessage(error)),
  });

  const write = useMutation({
    mutationFn: (operation: 'save' | 'publish') =>
      operation === 'publish'
        ? pipelinesApi.publishPipeline(projectId, pipeline.id)
        : pipelinesApi.savePipeline(projectId, pipeline.id, {
            definition_yaml: definition.definition_yaml,
            definition_json: definition.definition_json,
          }),
    onSuccess: async (_, operation) => {
      setDirty(false);
      onDirtyChange?.(false);
      message.success(operation === 'save' ? '流水线草稿已保存' : '新版本已发布');
      await sync();
    },
    onError: (error) => message.error(getErrorMessage(error)),
  });

  const diagram = buildDiagram(validated?.layers ?? [], definition.definition_json);

  return (
    <div className="atp-page-shell">
      {archived ? (
        <Alert type="warning" showIcon message="该流水线已归档，流程定义处于只读状态；如需修改请先执行恢复。" />
      ) : null}
      <CodeEditor
        title={`流程定义（${format.toUpperCase()}）`}
        value={text}
        language={format === 'json' ? 'json' : 'yaml'}
        height={260}
        readOnly={archived}
        onChange={(value) => {
          if (archived) return;
          setText(value);
          setDirty(true);
          onDirtyChange?.(true);
          setValidated(undefined);
        }}
      />
      <Space wrap>
        <Button
          disabled={!text.trim() || json?.ok === false || write.isPending}
          loading={validate.isPending}
          onClick={() => validate.mutate()}
        >
          校验并预览
        </Button>
        <Button
          disabled={archived || !dirty || json?.ok === false}
          loading={write.isPending}
          onClick={() => write.mutate('save')}
        >
          保存草稿
        </Button>
        <Button
          type="primary"
          disabled={archived || dirty || (!pipeline.local_project_id && !pipeline.repository_id)}
          loading={write.isPending}
          onClick={() => write.mutate('publish')}
        >
          发布版本
        </Button>
        <Tag>当前 v{pipeline.current_version}</Tag>
        <Tag color={pipeline.published_version ? 'blue' : 'default'}>
          {pipeline.published_version ? `已发布 v${pipeline.published_version}` : '未发布'}
        </Tag>
        {dirty ? <Tag color="orange">存在未保存修改</Tag> : null}
      </Space>
      {validated && !validated.valid ? (
        <Alert type="error" message={validated.errors?.join('；') || '流程定义未通过校验'} />
      ) : null}
      {validated?.valid ? (
        <Card size="small" title={format === 'json' ? '步骤依赖图' : '步骤执行层级'}>
          {diagram.nodes.length ? (
            <div className="atp-pipeline-flow">
              <ReactFlow key={text} nodes={diagram.nodes} edges={diagram.edges} fitView nodesConnectable={false}>
                <Background gap={16} color="var(--atp-border)" />
                <Controls />
                <MiniMap pannable zoomable />
              </ReactFlow>
            </div>
          ) : (
            <EmptyState description="没有可显示的步骤" />
          )}
        </Card>
      ) : null}
    </div>
  );
}
