/**
 * 测试用例 4 步多格式多文件导入弹窗：支持拖拽多文件队列顺序处理、逐表表头行与字段映射、preview_digest 防漂移锁、校验预览与结果下载。
 */
import { DownloadOutlined } from '@ant-design/icons';
import { Alert, App, Button, List, Modal, Space, Steps, Tag, Typography } from 'antd';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { TestCaseImportConfigStep } from '@/domains/test-management/components/TestCaseImportConfigStep';
import { TestCaseImportPreviewStep, TestCaseImportResultStep } from '@/domains/test-management/components/TestCaseImportPreviewStep';
import { useCaseImportQueue } from '@/domains/test-management/hooks/useCaseImportQueue';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { TestSuiteOut } from '@/shared/api/types';
import { FileDropQueue, type QueuedFileItem } from '@/shared/components/FileDropQueue';
import { downloadBlob } from '@/shared/lib/fileDownload';

interface TestCaseImportModalProps {
  projectId: number;
  open: boolean;
  suites: TestSuiteOut[];
  defaultSuiteId?: number;
  onClose: () => void;
}

export function TestCaseImportModal({ projectId, open, suites, defaultSuiteId, onClose }: TestCaseImportModalProps) {
  const { message } = App.useApp();
  const q = useCaseImportQueue(projectId, defaultSuiteId);
  const noSheetSelected = q.preview?.file_format === 'xlsx' && (q.preview.available_sheets?.length ?? 0) > 0 && q.sheetNames.length === 0;
  const defaultSuiteName = suites.find((s) => s.id === q.targetSuiteId)?.name;

  const handleClose = () => {
    q.resetAll();
    onClose();
  };

  const handleStartNextFile = (target: QueuedFileItem) => {
    q.resetParseState();
    q.setActiveUid(target.uid);
    void q.runPreview(1, { fileItem: target, sheets: [], nextHeaderRows: {}, nextMappings: {} });
  };

  return (
    <Modal
      title="导入测试用例" open={open} width={960} onCancel={handleClose} destroyOnHidden
      footer={
        <Space>
          <Button onClick={handleClose} disabled={q.busy}>{q.step === 3 && !q.nextPendingItem ? '完成关闭' : '取消'}</Button>
          {q.step === 0 && (
            <Button
              type="primary" loading={q.busy} disabled={!q.activeItem}
              onClick={() => { if (q.activeItem) { q.setActiveUid(q.activeItem.uid); void q.runPreview(1, { fileItem: q.activeItem, sheets: [], nextHeaderRows: {} }); } }}
            >
              下一步：工作表与映射
            </Button>
          )}
          {q.step === 1 && (
            <>
              <Button onClick={() => q.setStep(0)} disabled={q.busy}>上一步</Button>
              <Button type="primary" loading={q.busy} disabled={q.sheetsMissingTitle.length > 0 || noSheetSelected} onClick={() => void q.runPreview(2, { submitMapping: true })}>
                校验并预览行数据
              </Button>
            </>
          )}
          {q.step === 2 && (
            <>
              <Button onClick={() => q.setStep(1)} disabled={q.busy}>返回调整</Button>
              {(q.digestStale || q.digestConflictMsg) && (
                <Button loading={q.busy} onClick={() => void q.runPreview(2, { submitMapping: true })}>重新校验预览</Button>
              )}
              <Button
                type="primary" loading={q.busy}
                disabled={q.digestStale || Boolean(q.digestConflictMsg) || !q.preview?.preview_digest || q.preview.total_rows === 0 || (!q.partialSuccess && q.preview.invalid_rows > 0)}
                onClick={() => void q.runConfirm()}
              >
                确认导入
              </Button>
            </>
          )}
          {q.step === 3 && q.nextPendingItem && (
            <Button type="primary" onClick={() => handleStartNextFile(q.nextPendingItem!)}>
              处理下一文件：{q.nextPendingItem.file.name}
            </Button>
          )}
        </Space>
      }
    >
      <Space direction="vertical" size={14} style={{ width: '100%' }}>
        <Steps size="small" current={q.step} items={[{ title: '上传文件' }, { title: '工作表与映射' }, { title: '校验预览' }, { title: '导入结果' }]} />
        {q.files.length > 1 && q.activeItem && q.step > 0 && (
          <Alert type="info" showIcon message={`批量队列（共 ${q.files.length} 个文件，已完成 ${q.files.filter((f) => f.status === 'done').length} 个）· 当前文件：${q.activeItem.file.name}`} />
        )}
        {q.step === 0 && (
          <Space direction="vertical" size={12} style={{ width: '100%' }}>
            <Space wrap>
              <Button size="small" icon={<DownloadOutlined />} onClick={() => void testManagementApi.downloadImportTemplate(projectId, 'xlsx').then((b) => downloadBlob(b, 'test_cases_native_template.xlsx')).catch((e) => message.error(getErrorMessage(e, '模板下载失败')))}>下载原生双表 XLSX 模板</Button>
              <Button size="small" icon={<DownloadOutlined />} onClick={() => void testManagementApi.downloadImportTemplate(projectId, 'csv').then((b) => downloadBlob(b, 'test_cases_template.csv')).catch((e) => message.error(getErrorMessage(e, '模板下载失败')))}>下载 CSV 模板</Button>
            </Space>
            <FileDropQueue
              accept=".xlsx,.csv,.xmind" multiple maxSizeBytes={10 * 1024 * 1024}
              title="点击选择或拖拽一个或多个 XLSX / CSV / XMind 用例文件"
              hint="支持多文件排队顺序导入；仅支持 .xlsx（原生双表及多工作表）、.csv（UTF-8/GB18030）与 .xmind"
              items={q.files}
              onAddFiles={(added) => {
                const newItems: QueuedFileItem[] = added.map((file, i) => ({
                  uid: `${file.name}-${file.size}-${Date.now()}-${i}-${Math.random().toString(36).slice(2, 6)}`,
                  file, status: 'pending', detail: '待配置导入',
                }));
                q.setFiles((prev) => [...prev, ...newItems]);
                if (!q.activeUid && newItems[0]) q.setActiveUid(newItems[0].uid);
              }}
              onRemove={(uid) => {
                q.setFiles((prev) => prev.filter((f) => f.uid !== uid));
                if (q.activeUid === uid) { q.resetParseState(); q.setActiveUid(null); }
              }}
            />
          </Space>
        )}
        {q.step === 1 && q.preview && (
          <TestCaseImportConfigStep
            preview={q.preview} suites={suites} sheetNames={q.sheetNames}
            onSheetNamesChange={(vals) => { q.setSheetNames(vals); q.setDigestStale(true); if (vals.length > 0) void q.runPreview(1, { sheets: vals }); }}
            draftHeaderRows={q.draftHeaderRows} manualHeaderRows={q.manualHeaderRows}
            onDraftHeaderRowChange={(s, r) => q.setDraftHeaderRows((p) => ({ ...p, [s]: r }))}
            onApplyHeaderRow={(s, r) => {
              const nextMaps = { ...q.sheetFieldMappings }; delete nextMaps[s];
              q.setDigestStale(true);
              void q.runPreview(1, { nextHeaderRows: { ...q.manualHeaderRows, [s]: r }, nextMappings: nextMaps });
            }}
            onResetHeaderRow={(s) => {
              const nextRows = { ...q.manualHeaderRows }; delete nextRows[s];
              const nextMaps = { ...q.sheetFieldMappings }; delete nextMaps[s];
              q.setDigestStale(true);
              void q.runPreview(1, { nextHeaderRows: nextRows, nextMappings: nextMaps });
            }}
            useSheetAsSuite={q.useSheetAsSuite} onUseSheetAsSuiteChange={(v) => { q.setUseSheetAsSuite(v); q.setDigestStale(true); }}
            targetSuiteId={q.targetSuiteId} onTargetSuiteChange={q.setTargetSuiteId}
            defaultCaseType={q.defaultCaseType} onDefaultCaseTypeChange={(v) => { q.setDefaultCaseType(v); q.setDigestStale(true); }}
            autoBindApi={q.autoBindApi} onAutoBindApiChange={(v) => { q.setAutoBindApi(v); q.setDigestStale(true); }}
            duplicateStrategy={q.duplicateStrategy} onDuplicateStrategyChange={(v) => { q.setDuplicateStrategy(v); q.setDigestStale(true); }}
            partialSuccess={q.partialSuccess} onPartialSuccessChange={q.setPartialSuccess}
            sheetFieldMappings={q.sheetFieldMappings}
            onSheetMappingChange={(s, h, val) => {
              q.setDigestStale(true);
              q.setSheetFieldMappings((prev) => ({ ...prev, [s]: { ...(prev[s] ?? {}), [h]: val } }));
            }}
            sheetsMissingTitle={q.sheetsMissingTitle} busy={q.busy}
          />
        )}
        {q.step === 2 && q.preview && (
          <TestCaseImportPreviewStep
            preview={q.preview} defaultSuiteName={defaultSuiteName} digestStale={q.digestStale}
            digestConflictMsg={q.digestConflictMsg} busy={q.busy} onRePreview={() => void q.runPreview(2, { submitMapping: true })}
          />
        )}
        {q.step === 3 && q.result && (
          <Space direction="vertical" size={12} style={{ width: '100%' }}>
            <TestCaseImportResultStep result={q.result} />
            {q.files.length > 1 && (
              <List
                size="small" bordered header={<Typography.Text strong>批量文件队列状态</Typography.Text>}
                dataSource={q.files}
                renderItem={(it) => (
                  <List.Item extra={it.detail ? <Typography.Text type="secondary">{it.detail}</Typography.Text> : null}>
                    <Space size={8}>
                      <Typography.Text>{it.file.name}</Typography.Text>
                      <Tag color={it.status === 'done' ? 'success' : it.status === 'error' ? 'error' : 'default'}>
                        {it.status === 'done' ? '已导入' : it.status === 'error' ? '失败' : '待处理'}
                      </Tag>
                    </Space>
                  </List.Item>
                )}
              />
            )}
          </Space>
        )}
      </Space>
    </Modal>
  );
}
