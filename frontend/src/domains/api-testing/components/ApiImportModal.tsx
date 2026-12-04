/**
 * 接口定义 4 步统一导入弹窗：支持文件拖拽/选择与文本粘贴、目录/标签/冲突策略、只读差异预览（含指纹）与逐文件确认。
 */
import { useQueryClient } from '@tanstack/react-query';
import { App, Button, Modal, Space, Steps } from 'antd';
import { useRef, useState } from 'react';
import { apiTestingApi } from '@/domains/api-testing/api/apiTestingApi';
import {
  ApiImportPolicyStep,
  ApiImportSourceStep,
  detectApiFormat,
  type ApiSourceFormat,
} from '@/domains/api-testing/components/ApiImportConfigStep';
import {
  ApiImportOutcomeStep,
  ApiImportPreviewStep,
  type ApiImportSourceOutcome,
  type ApiImportSourcePreview,
} from '@/domains/api-testing/components/ApiImportPreviewStep';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { ApiCollectionOut } from '@/shared/api/types';
import type { QueuedFileItem } from '@/shared/components/FileDropQueue';

interface ApiImportModalProps {
  projectId: number;
  open: boolean;
  collections: ApiCollectionOut[];
  defaultCollectionId?: number;
  onClose: () => void;
}

export function ApiImportModal({ projectId, open, collections, defaultCollectionId, onClose }: ApiImportModalProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const [step, setStep] = useState(0);
  const [inputMode, setInputMode] = useState<'file' | 'paste'>('file');
  const [format, setFormat] = useState<ApiSourceFormat>('openapi');
  const [files, setFiles] = useState<QueuedFileItem[]>([]);
  const [pasteText, setPasteText] = useState('');
  const [collectionId, setCollectionId] = useState<number | undefined>(defaultCollectionId);
  const [autoCreateCollections, setAutoCreateCollections] = useState(true);
  const [extraTags, setExtraTags] = useState<string[]>([]);
  const [conflictStrategy, setConflictStrategy] = useState<'skip' | 'overwrite'>('skip');
  const [previews, setPreviews] = useState<ApiImportSourcePreview[]>([]);
  const [outcomes, setOutcomes] = useState<ApiImportSourceOutcome[]>([]);
  const [busy, setBusy] = useState(false);
  const cancelRef = useRef(false);

  const handleClose = () => {
    cancelRef.current = true;
    setStep(0);
    setFiles([]);
    setPasteText('');
    setPreviews([]);
    setOutcomes([]);
    setConflictStrategy('skip');
    setExtraTags([]);
    setBusy(false);
    onClose();
  };

  const handleAddFiles = (added: File[]) => {
    setFiles((prev) => [
      ...prev,
      ...added.map((file) => ({
        uid: `${file.name}-${file.size}-${Date.now()}-${Math.random()}`,
        file,
        status: 'pending' as const,
      })),
    ]);
  };

  const runPreview = async () => {
    cancelRef.current = false;
    setBusy(true);
    try {
      const sources: Array<{ uid: string; label: string; sourceType: ApiSourceFormat; content: string }> = [];
      if (inputMode === 'file') {
        for (const item of files) {
          const text = await item.file.text();
          sources.push({ uid: item.uid, label: item.file.name, sourceType: detectApiFormat(item.file.name, text), content: text });
        }
      } else if (pasteText.trim()) {
        sources.push({ uid: 'paste-source', label: `粘贴文本 (${format})`, sourceType: format, content: pasteText });
      }
      if (sources.length === 0) {
        message.warning('请先拖入/选择文件或粘贴接口定义文本');
        return;
      }
      const nextPreviews: ApiImportSourcePreview[] = [];
      for (const src of sources) {
        if (cancelRef.current) return;
        try {
          const preview = await apiTestingApi.previewImportApis(projectId, {
            source_type: src.sourceType,
            content: src.content,
            collection_id: collectionId ?? null,
            auto_create_collections: autoCreateCollections,
            conflict_strategy: conflictStrategy,
            tags: extraTags,
          });
          nextPreviews.push({ ...src, preview });
          setFiles((prev) => prev.map((f) => (f.uid === src.uid ? { ...f, status: 'done', detail: `解析 ${preview.total_parsed} 条` } : f)));
        } catch (err) {
          const errMsg = getErrorMessage(err, '解析失败');
          nextPreviews.push({ ...src, error: errMsg });
          setFiles((prev) => prev.map((f) => (f.uid === src.uid ? { ...f, status: 'error', detail: errMsg } : f)));
        }
      }
      setPreviews(nextPreviews);
      setStep(2);
    } finally {
      setBusy(false);
    }
  };

  const runConfirm = async () => {
    if (busy) return;
    cancelRef.current = false;
    setBusy(true);
    try {
      const nextOutcomes: ApiImportSourceOutcome[] = [];
      for (const item of previews) {
        if (cancelRef.current) return;
        if (!item.preview || item.error) {
          nextOutcomes.push({ uid: item.uid, label: item.label, error: item.error ?? '未通过预览校验' });
          continue;
        }
        try {
          const result = await apiTestingApi.importApis(projectId, {
            source_type: item.sourceType,
            content: item.content,
            collection_id: collectionId ?? null,
            auto_create_collections: autoCreateCollections,
            conflict_strategy: conflictStrategy,
            tags: extraTags,
            preview_fingerprint: item.preview.preview_fingerprint,
          });
          nextOutcomes.push({ uid: item.uid, label: item.label, result });
        } catch (err) {
          const msg = getErrorMessage(err, '导入失败');
          nextOutcomes.push({
            uid: item.uid,
            label: item.label,
            error: msg,
            staleConflict: msg.includes('过期') || msg.includes('409'),
          });
        }
      }
      setOutcomes(nextOutcomes);
      setStep(3);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'apis'] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.apiTesting.collections(projectId) });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'api-collections-tree'] });
    } finally {
      setBusy(false);
    }
  };

  const hasValidPreview = previews.some((p) => Boolean(p.preview && !p.error));
  const hasStaleConflict = outcomes.some((o) => o.staleConflict);

  return (
    <Modal
      title="导入接口定义"
      open={open}
      width={840}
      onCancel={handleClose}
      destroyOnHidden
      footer={
        <Space>
          <Button onClick={handleClose}>{step === 3 ? '关闭' : '取消'}</Button>
          {step === 0 && (
            <Button
              type="primary"
              disabled={inputMode === 'file' ? files.length === 0 : !pasteText.trim()}
              onClick={() => setStep(1)}
            >
              下一步：目录与冲突策略
            </Button>
          )}
          {step === 1 && (
            <>
              <Button onClick={() => setStep(0)} disabled={busy}>上一步</Button>
              <Button type="primary" loading={busy} onClick={() => void runPreview()}>生成变更预览</Button>
            </>
          )}
          {step === 2 && (
            <>
              <Button onClick={() => setStep(1)} disabled={busy}>调整策略</Button>
              <Button type="primary" loading={busy} disabled={!hasValidPreview} onClick={() => void runConfirm()}>确认导入</Button>
            </>
          )}
          {step === 3 && hasStaleConflict && (
            <Button type="primary" loading={busy} onClick={() => void runPreview()}>重新预览</Button>
          )}
        </Space>
      }
    >
      <Space direction="vertical" size={16} style={{ width: '100%' }}>
        <Steps
          size="small"
          current={step}
          items={[
            { title: '选择文件或粘贴' },
            { title: '目录与冲突策略' },
            { title: '变更预览' },
            { title: '确认结果' },
          ]}
        />
        {step === 0 && (
          <ApiImportSourceStep
            inputMode={inputMode}
            onInputModeChange={setInputMode}
            format={format}
            onFormatChange={setFormat}
            files={files}
            onAddFiles={handleAddFiles}
            onRemoveFile={(uid) => setFiles((prev) => prev.filter((f) => f.uid !== uid))}
            pasteText={pasteText}
            onPasteTextChange={setPasteText}
          />
        )}
        {step === 1 && (
          <ApiImportPolicyStep
            collections={collections}
            collectionId={collectionId}
            onCollectionChange={setCollectionId}
            autoCreateCollections={autoCreateCollections}
            onAutoCreateCollectionsChange={setAutoCreateCollections}
            extraTags={extraTags}
            onExtraTagsChange={setExtraTags}
            conflictStrategy={conflictStrategy}
            onConflictStrategyChange={setConflictStrategy}
          />
        )}
        {step === 2 && <ApiImportPreviewStep previews={previews} conflictStrategy={conflictStrategy} />}
        {step === 3 && <ApiImportOutcomeStep outcomes={outcomes} />}
      </Space>
    </Modal>
  );
}
