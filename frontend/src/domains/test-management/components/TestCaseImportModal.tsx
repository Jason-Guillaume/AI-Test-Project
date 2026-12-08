/**
 * 测试用例 4 步多格式导入弹窗：XLSX/CSV/XMind 拖拽上传、多工作表与表头行映射、默认类型/接口自动绑定、校验预览与结果下载。
 */
import { DownloadOutlined } from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import { App, Button, Modal, Space, Steps } from 'antd';
import { useRef, useState } from 'react';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { TestCaseImportConfigStep } from '@/domains/test-management/components/TestCaseImportConfigStep';
import { TestCaseImportPreviewStep, TestCaseImportResultStep } from '@/domains/test-management/components/TestCaseImportPreviewStep';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { Schemas, TestSuiteOut } from '@/shared/api/types';
import { FileDropQueue, type QueuedFileItem } from '@/shared/components/FileDropQueue';
import { downloadBlob } from '@/shared/lib/fileDownload';

interface TestCaseImportModalProps {
  projectId: number;
  open: boolean;
  suites: TestSuiteOut[];
  defaultSuiteId?: number;
  onClose: () => void;
}

const buildSubmitMapping = (headers: string[], raw: Record<string, string>): Record<string, string> | undefined =>
  headers.length === 0 ? undefined : Object.fromEntries(headers.map((h) => [h, raw[h] ?? '']));

const resolveSelectedSheets = (data: Schemas['ImportPreviewOut']): string[] =>
  data.selected_sheets?.length ? data.selected_sheets : data.selected_sheet ? [data.selected_sheet] : [];

export function TestCaseImportModal({ projectId, open, suites, defaultSuiteId, onClose }: TestCaseImportModalProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const requestSeqRef = useRef(0);

  const [step, setStep] = useState(0);
  const [files, setFiles] = useState<QueuedFileItem[]>([]);
  const [sheetNames, setSheetNames] = useState<string[]>([]);
  const [manualHeaderRow, setManualHeaderRow] = useState<number | undefined>(undefined);
  const [draftHeaderRow, setDraftHeaderRow] = useState<number | undefined>(undefined);
  const [useSheetAsSuite, setUseSheetAsSuite] = useState(true);
  const [defaultCaseType, setDefaultCaseType] = useState<'manual' | 'api' | 'web' | 'script' | 'scenario'>('manual');
  const [autoBindApi, setAutoBindApi] = useState(false);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [targetSuiteId, setTargetSuiteId] = useState<number | undefined>(defaultSuiteId);
  const [duplicateStrategy, setDuplicateStrategy] = useState<'skip' | 'overwrite' | 'create_new'>('skip');
  const [partialSuccess, setPartialSuccess] = useState(false);
  const [preview, setPreview] = useState<Schemas['ImportPreviewOut'] | null>(null);
  const [result, setResult] = useState<Schemas['ImportConfirmOut'] | null>(null);
  const [busy, setBusy] = useState(false);

  const activeFile = files[0]?.file ?? null;
  const needsMapping = !!preview && preview.file_format !== 'xmind' && !preview.is_native_format;
  const hasTitleMapping = !needsMapping || Object.values(mapping).includes('title');
  const noSheetSelected = preview?.file_format === 'xlsx' && (preview.available_sheets?.length ?? 0) > 0 && sheetNames.length === 0;

  const resetParseState = () => {
    requestSeqRef.current += 1;
    setSheetNames([]);
    setManualHeaderRow(undefined);
    setDraftHeaderRow(undefined);
    setUseSheetAsSuite(true);
    setMapping({});
    setPreview(null);
    setResult(null);
    setBusy(false);
  };

  const handleClose = () => {
    setStep(0);
    setFiles([]);
    resetParseState();
    setDefaultCaseType('manual');
    setAutoBindApi(false);
    setTargetSuiteId(defaultSuiteId);
    setDuplicateStrategy('skip');
    setPartialSuccess(false);
    onClose();
  };

  const handleDownloadTemplate = async (fmt: 'xlsx' | 'csv') => {
    try {
      const blob = await testManagementApi.downloadImportTemplate(projectId, fmt);
      downloadBlob(blob, fmt === 'xlsx' ? 'test_cases_native_template.xlsx' : 'test_cases_template.csv');
    } catch (err) {
      message.error(getErrorMessage(err, '模板下载失败'));
    }
  };

  const runPreview = async (nextStep: number, opts?: { sheets?: string[]; headerRow?: number | null; submitMapping?: boolean }) => {
    if (!activeFile) return;
    const seq = ++requestSeqRef.current;
    setBusy(true);
    try {
      const targetSheets = opts?.sheets ?? sheetNames;
      const targetHeaderRow = opts && 'headerRow' in opts ? opts.headerRow : manualHeaderRow;
      const submittedMapping = opts?.submitMapping && needsMapping ? buildSubmitMapping(preview?.detected_headers ?? [], mapping) : undefined;
      const data = await testManagementApi.previewImportCases(projectId, activeFile, {
        sheet_names: targetSheets.length > 0 ? targetSheets : undefined,
        header_row: targetHeaderRow ?? undefined,
        use_sheet_as_suite: useSheetAsSuite,
        default_case_type: defaultCaseType,
        auto_bind_api: autoBindApi,
        field_mapping: submittedMapping,
      });
      if (seq !== requestSeqRef.current) return;
      setPreview(data);
      setSheetNames(resolveSelectedSheets(data));
      setManualHeaderRow(targetHeaderRow ?? undefined);
      setDraftHeaderRow(data.header_row ?? 1);
      setMapping(data.applied_mapping ?? {});
      setStep(nextStep);
    } catch (err) {
      if (seq !== requestSeqRef.current) return;
      if (opts?.sheets !== undefined) setSheetNames(preview ? resolveSelectedSheets(preview) : []);
      if (opts && 'headerRow' in opts) setDraftHeaderRow(preview?.header_row ?? 1);
      message.error(getErrorMessage(err, '解析预览失败'));
    } finally {
      if (seq === requestSeqRef.current) setBusy(false);
    }
  };

  const runConfirm = async () => {
    if (!activeFile || busy) return;
    const seq = ++requestSeqRef.current;
    setBusy(true);
    try {
      const res = await testManagementApi.confirmImportCases(projectId, activeFile, {
        sheet_names: sheetNames.length > 0 ? sheetNames : undefined,
        header_row: manualHeaderRow,
        use_sheet_as_suite: useSheetAsSuite,
        default_case_type: defaultCaseType,
        auto_bind_api: autoBindApi,
        field_mapping: needsMapping ? buildSubmitMapping(preview?.detected_headers ?? [], mapping) : undefined,
        duplicate_strategy: duplicateStrategy,
        partial_success: partialSuccess,
        default_suite_id: targetSuiteId ?? null,
      });
      if (seq !== requestSeqRef.current) return;
      setResult(res);
      setStep(3);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.testManagement.suites(projectId) });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-suites-tree'] });
    } catch (err) {
      if (seq === requestSeqRef.current) message.error(getErrorMessage(err, '确认导入失败'));
    } finally {
      if (seq === requestSeqRef.current) setBusy(false);
    }
  };

  return (
    <Modal
      title="导入测试用例" open={open} width={900} onCancel={handleClose} destroyOnHidden
      footer={
        <Space>
          <Button onClick={handleClose}>{step === 3 ? '关闭' : '取消'}</Button>
          {step === 0 && (
            <Button type="primary" loading={busy} disabled={!activeFile} onClick={() => void runPreview(1, { sheets: [], headerRow: null })}>
              下一步：工作表与字段映射
            </Button>
          )}
          {step === 1 && (
            <>
              <Button onClick={() => setStep(0)} disabled={busy}>上一步</Button>
              <Button type="primary" loading={busy} disabled={!hasTitleMapping || noSheetSelected} onClick={() => void runPreview(2, { submitMapping: true })}>
                校验并预览行数据
              </Button>
            </>
          )}
          {step === 2 && (
            <>
              <Button onClick={() => setStep(1)} disabled={busy}>返回调整</Button>
              <Button type="primary" loading={busy} disabled={!preview || preview.total_rows === 0 || (!partialSuccess && preview.invalid_rows > 0)} onClick={() => void runConfirm()}>
                确认导入
              </Button>
            </>
          )}
        </Space>
      }
    >
      <Space direction="vertical" size={16} style={{ width: '100%' }}>
        <Steps size="small" current={step} items={[{ title: '上传文件' }, { title: '工作表与映射' }, { title: '校验预览' }, { title: '导入结果' }]} />
        {step === 0 && (
          <Space direction="vertical" size={12} style={{ width: '100%' }}>
            <Space wrap>
              <Button size="small" icon={<DownloadOutlined />} onClick={() => void handleDownloadTemplate('xlsx')}>下载原生双表 XLSX 模板</Button>
              <Button size="small" icon={<DownloadOutlined />} onClick={() => void handleDownloadTemplate('csv')}>下载 CSV 模板</Button>
            </Space>
            <FileDropQueue
              accept=".xlsx,.csv,.xmind" multiple={false} maxSizeBytes={10 * 1024 * 1024}
              title="点击选择或拖拽 XLSX / CSV / XMind 用例文件"
              hint="仅支持 .xlsx（支持原生双表与多工作表普通表格）、.csv（UTF-8/GB18030）与 .xmind；不支持旧版 .xls"
              items={files}
              onAddFiles={(added) => { resetParseState(); setFiles([{ uid: `${added[0].name}-${Date.now()}`, file: added[0], status: 'pending' }]); }}
              onRemove={() => { resetParseState(); setFiles([]); }}
            />
          </Space>
        )}
        {step === 1 && preview && (
          <TestCaseImportConfigStep
            preview={preview} suites={suites} sheetNames={sheetNames}
            onSheetNamesChange={(vals) => { setSheetNames(vals); if (vals.length > 0) void runPreview(1, { sheets: vals, headerRow: null }); }}
            headerRow={draftHeaderRow} isManualHeaderRow={manualHeaderRow !== undefined}
            onHeaderRowChange={setDraftHeaderRow}
            onApplyHeaderRow={(row) => void runPreview(1, { headerRow: row })}
            onResetHeaderRow={() => void runPreview(1, { headerRow: null })}
            useSheetAsSuite={useSheetAsSuite} onUseSheetAsSuiteChange={setUseSheetAsSuite}
            targetSuiteId={targetSuiteId} onTargetSuiteChange={setTargetSuiteId}
            defaultCaseType={defaultCaseType} onDefaultCaseTypeChange={setDefaultCaseType}
            autoBindApi={autoBindApi} onAutoBindApiChange={setAutoBindApi}
            duplicateStrategy={duplicateStrategy} onDuplicateStrategyChange={setDuplicateStrategy}
            partialSuccess={partialSuccess} onPartialSuccessChange={setPartialSuccess}
            mapping={mapping} onMappingChange={(h, val) => setMapping((prev) => ({ ...prev, [h]: val }))}
            hasTitleMapping={hasTitleMapping} busy={busy}
          />
        )}
        {step === 2 && preview && <TestCaseImportPreviewStep preview={preview} />}
        {step === 3 && result && <TestCaseImportResultStep result={result} />}
      </Space>
    </Modal>
  );
}
