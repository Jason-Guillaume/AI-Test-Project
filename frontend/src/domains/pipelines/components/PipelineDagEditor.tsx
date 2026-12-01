import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Background, Controls, MiniMap, ReactFlow, type Edge, type Node } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { Alert, App, Button, Card, Select, Space } from 'antd';
import { useState } from 'react';
import { pipelinesApi } from '../api/pipelinesApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { PipelineOut, Schemas } from '@/shared/api/types';
import { CodeEditor } from '@/shared/components/CodeEditor';
import { EmptyState } from '@/shared/components/StateViews';
import { safeJsonParse, safeJsonStringify } from '@/shared/lib/formatters';

function buildDiagram(layers: string[][], definition: Record<string, unknown>) {
  const nodes: Node[] = layers.flatMap((layer, column) => layer.map((id, row) => ({
    id, position: { x: column * 240, y: row * 110 }, data: { label: id },
    style: { color: 'var(--atp-text)', background: 'var(--atp-surface)', borderColor: 'var(--atp-borderStrong)' },
  })));
  const edges: Edge[] = Array.isArray(definition.steps) ? definition.steps.flatMap((step) => {
    if (!step || typeof step !== 'object' || typeof step.id !== 'string' || !Array.isArray(step.depends_on)) return [];
    return step.depends_on.filter((source: unknown): source is string => typeof source === 'string').map((source: string) => ({
      id: `${source}-${step.id}`, source, target: step.id,
    }));
  }) : [];
  return { nodes, edges };
}

export function PipelineDagEditor({ projectId, pipelines, yamlValue, onYamlChange }: {
  projectId: number;
  pipelines: PipelineOut[];
  yamlValue: string;
  onYamlChange: (value: string) => void;
}) {
  const [selectedId, selectPipeline] = useState<number>();
  const active = pipelines.find((item) => item.id === selectedId);
  return (
    <div className="atp-page-shell">
      <Select aria-label="选择流水线" value={selectedId} allowClear placeholder="新建流程草稿"
        options={pipelines.map((item) => ({ value: item.id, label: item.name }))} onChange={selectPipeline} />
      <PipelineDefinition key={active?.id ?? 'create'} projectId={projectId} pipeline={active}
        initialText={yamlValue} onDraftChange={onYamlChange} />
    </div>
  );
}

function PipelineDefinition({ projectId, pipeline, initialText, onDraftChange }: {
  projectId: number;
  pipeline?: PipelineOut;
  initialText: string;
  onDraftChange: (value: string) => void;
}) {
  const { message } = App.useApp();
  const client = useQueryClient();
  const format = pipeline?.definition_format ?? 'yaml';
  const [text, setText] = useState(() => format === 'json' ? safeJsonStringify(pipeline?.definition_json)
    : pipeline?.definition_yaml ?? initialText);
  const [validated, setValidated] = useState<Schemas['PipelineValidateResponse']>();
  const [dirty, setDirty] = useState(false);
  const json = format === 'json' ? safeJsonParse<Record<string, unknown>>(text) : null;
  const definition = {
    definition_format: format,
    definition_yaml: format === 'json' ? '' : text,
    definition_json: json?.ok ? json.data : {},
  };
  const sync = () => client.invalidateQueries({ queryKey: queryKeys.pipelines.list(projectId) });
  const validate = useMutation({
    mutationFn: () => pipelinesApi.validate(projectId, definition),
    onSuccess: setValidated,
    onError: (error) => message.error(getErrorMessage(error)),
  });
  const write = useMutation({
    mutationFn: (operation: 'save' | 'publish') => operation === 'publish'
      ? pipelinesApi.publishPipeline(projectId, pipeline!.id)
      : pipelinesApi.savePipeline(projectId, pipeline!.id, {
          definition_yaml: definition.definition_yaml, definition_json: definition.definition_json,
        }),
    onSuccess: async (_, operation) => {
      setDirty(false);
      message.success(operation === 'save' ? '流水线定义已保存' : '新版本已发布');
      await sync();
    },
    onError: (error) => message.error(getErrorMessage(error)),
  });
  const diagram = buildDiagram(validated?.layers ?? [], definition.definition_json);

  return (
    <div className="atp-page-shell">
      <CodeEditor title="流程定义" value={text} language={format === 'json' ? 'json' : 'yaml'} height={240}
        onChange={(value) => {
          setText(value);
          setDirty(true);
          setValidated(undefined);
          if (!pipeline) onDraftChange(value);
        }} />
      <Space wrap>
        <Button disabled={!text.trim() || json?.ok === false || write.isPending} loading={validate.isPending}
          onClick={() => validate.mutate()}>校验并预览</Button>
        {pipeline && <>
          <Button disabled={!dirty || json?.ok === false} loading={write.isPending} onClick={() => write.mutate('save')}>保存草稿</Button>
          <Button type="primary" disabled={dirty} loading={write.isPending} onClick={() => write.mutate('publish')}>发布版本</Button>
          <span>当前 v{pipeline.current_version} · 已发布 {pipeline.published_version ?? '—'}</span>
        </>}
      </Space>
      {validated && !validated.valid && <Alert type="error" message={validated.errors?.join('；') || '流程定义未通过校验'} />}
      {validated?.valid && <Card size="small" title={format === 'json' ? '步骤依赖图' : '步骤执行层级'}>
        {diagram.nodes.length ? <div className="atp-pipeline-flow">
          <ReactFlow key={text} nodes={diagram.nodes} edges={diagram.edges} fitView nodesConnectable={false}>
            <Background gap={16} color="var(--atp-border)" /><Controls /><MiniMap pannable zoomable />
          </ReactFlow>
        </div> : <EmptyState description="没有可显示的步骤" />}
      </Card>}
    </div>
  );
}
