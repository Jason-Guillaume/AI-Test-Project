/**
 * 共享上下文资产选择浮层（供首页对话、工作台和全局助手统一复用）：
 * 按需将项目真实接口、测试用例或知识库资产挂载到当前对话上下文。
 */
import { PlusOutlined } from '@ant-design/icons';
import { useQuery } from '@tanstack/react-query';
import { Button, Popover, Select, Space, Typography } from 'antd';
import { useState } from 'react';
import { httpClient } from '@/shared/api/httpClient';
import type { ContextReferenceItem } from '@/shared/context/PageContext';

interface AssetRow {
  id: number;
  name?: string;
  title?: string;
  method?: string;
  path?: string;
  version?: number;
  current_version?: number;
}

type AssetKind = 'api_definition' | 'test_case' | 'knowledge_base' | 'knowledge_document';

interface ContextPickerPopoverProps {
  projectId: number;
  onAttach: (item: ContextReferenceItem) => void;
}

export function ContextPickerPopover({ projectId, onAttach }: ContextPickerPopoverProps) {
  const [open, setOpen] = useState(false);
  const [assetType, setAssetType] = useState<AssetKind>('api_definition');

  const assetsQuery = useQuery({
    queryKey: ['superagent', projectId, 'picker-assets', assetType],
    enabled: open,
    queryFn: async (): Promise<AssetRow[]> => {
      if (assetType === 'api_definition') {
        const resp = await httpClient.get<{ items: AssetRow[] }>(`/projects/${projectId}/apis`, {
          params: { page: 1, page_size: 40 },
        });
        return resp.data.items ?? [];
      }
      if (assetType === 'test_case') {
        const resp = await httpClient.get<{ items: AssetRow[] }>(`/projects/${projectId}/test-cases`, {
          params: { page: 1, page_size: 40 },
        });
        return resp.data.items ?? [];
      }
      const kind = assetType === 'knowledge_base' ? 'bases' : 'documents';
      return (await httpClient.get<AssetRow[]>(`/projects/${projectId}/knowledge/${kind}`)).data ?? [];
    },
  });

  function handleSelect(assetId: number) {
    const found = (assetsQuery.data ?? []).find((a) => a.id === assetId);
    if (!found) return;
    const prefix = assetType === 'api_definition' ? '接口' : assetType === 'test_case' ? '用例' : '知识';
    const title = assetType === 'api_definition'
      ? `${found.method ?? ''} ${found.name ?? found.path ?? `#${found.id}`}`.trim()
      : `${found.title ?? found.name ?? `#${found.id}`}`.trim();
    onAttach({
      key: `${assetType}:${found.id}`,
      resource_type: assetType,
      resource_id: found.id,
      label: `${prefix} · ${title}`,
      revision: assetType === 'knowledge_base' ? undefined : found.version ?? found.current_version,
    });
    setOpen(false);
  }

  return (
    <Popover
      open={open}
      onOpenChange={setOpen}
      trigger="click"
      placement="topLeft"
      title="添加项目资产上下文"
      content={(
        <Space direction="vertical" size={8} style={{ width: 320 }}>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            当前项目已自动就绪，按需选择具体资产让 SuperAgent 聚焦分析。
          </Typography.Text>
          <Select<AssetKind>
            size="small"
            style={{ width: '100%' }}
            aria-label="选择资产类型"
            value={assetType}
            onChange={setAssetType}
            options={[
              { value: 'api_definition', label: '接口定义' },
              { value: 'test_case', label: '测试用例' },
              { value: 'knowledge_base', label: '知识库' },
              { value: 'knowledge_document', label: '知识库文档' },
            ]}
          />
          <Select<number>
            size="small"
            showSearch
            optionFilterProp="label"
            style={{ width: '100%' }}
            aria-label="选择具体资产"
            placeholder="搜索并点击添加资产…"
            loading={assetsQuery.isPending}
            value={undefined}
            onChange={handleSelect}
            options={(assetsQuery.data ?? []).map((a) => ({
              value: a.id,
              label: `#${a.id} ${a.method ? `${a.method} ` : ''}${a.name ?? a.title ?? a.path ?? ''}`,
            }))}
          />
        </Space>
      )}
    >
      <Button size="small" icon={<PlusOutlined />} className="atp-pill-button">
        上下文
      </Button>
    </Popover>
  );
}
