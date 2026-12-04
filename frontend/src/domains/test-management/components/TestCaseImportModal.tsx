/**
 * 测试用例 4 步多格式导入弹窗：XLSX/CSV/XMind 拖拽上传、工作表选择与字段映射、行级校验预览、结果与错误 CSV 下载。
 */
import { DownloadOutlined } from '@ant-design/icons';
import { useQueryClient } from '@tanstack/react-query';
import { App, Button, Modal, Space, Steps } from 'antd';
import { useState } from 'react';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { TestCaseImportConfigStep } from '@/domains/test-management/components/TestCaseImportConfigStep';
import {
  TestCaseImportPreviewStep,
  TestCaseImportResultStep,
} from '@/domains/test-management/components/TestCaseImportPreviewStep';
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

export function TestCaseImportModal({ projectId, open, suites, defaultSuiteId, onClose }: TestCaseImportModalProps) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();

  const [step, setStep] = useState(0);
  const [files, setFiles] = useState<QueuedFileItem[]>([]);
  const [sheetName, setSheetName] = useState<string | undefined>(undefined);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [targetSuiteId, setTargetSuiteId] = useState<number | undefined>(defaultSuiteId);
  const [duplicateStrategy, setDuplicateStrategy] = useState<'skip' | 'overwrite' | 'create_new'>('skip');
  const [partialSuccess, setPartialSuccess] = useState(false);
  const [preview, setPreview] = useState<Schemas['ImportPreviewOut'] | null>(null);
  const [result, setResult] = useState<Schemas['ImportConfirmOut'] | null>(null);
  const [busy, setBusy] = useState(false);

  const activeFile = files[0]?.file ?? null;

  const handleClose = () => {
    setStep(0);
    setFiles([]);
    setSheetName(undefined);
    setMapping({});
    setTargetSuiteId(defaultSuiteId);
    setDuplicateStrategy('skip');
    setPartialSuccess(false);
    setPreview(null);
    setResult(null);
    setBusy(false);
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

  const cleanMapping = (raw: Record<string, string>) => {
    const out: Record<string, string> = {};
    Object.entries(raw).forEach(([k, v]) => {
      if (v) out[k] = v;
    });
    return Object.keys(out).length > 0 ? out : undefined;
  };

  const runPreview = async (nextStep: number, opts?: { sheet?: string; customMapping?: Record<string, string> }) => {
    if (!activeFile) return;
    setBusy(true);
    try {
      const data = await testManagementApi.previewImportCases(projectId, activeFile, {
        sheet_name: opts?.sheet ?? sheetName,
        field_mapping: cleanMapping(opts?.customMapping ?? mapping),
      });
      setPreview(data);
      setSheetName(data.selected_sheet ?? undefined);
      setMapping(data.applied_mapping ?? {});
      setStep(nextStep);
    } catch (err) {
      message.error(getErrorMessage(err, '解析预览失败'));
    } finally {
      setBusy(false);
    }
  };

  const runConfirm = async () => {
    if (!activeFile || busy) return;
    setBusy(true);
    try {
      const res = await testManagementApi.confirmImportCases(projectId, activeFile, {
        sheet_name: sheetName,
        field_mapping: cleanMapping(mapping),
        duplicate_strategy: duplicateStrategy,
        partial_success: partialSuccess,
        default_suite_id: targetSuiteId ?? null,
      });
      setResult(res);
      setStep(3);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.testManagement.suites(projectId) });
    } catch (err) {
      message.error(getErrorMessage(err, '确认导入失败'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title="导入测试用例"
      open={open}
      width={860}
      onCancel={handleClose}
      destroyOnHidden
      footer={
        <Space>
          <Button onClick={handleClose}>{step === 3 ? '关闭' : '取消'}</Button>
          {step === 0 && (
            <Button type="primary" loading={busy} disabled={!activeFile} onClick={() => void runPreview(1)}>
              下一步：工作表与字段映射
            </Button>
          )}
          {step === 1 && (
            <>
              <Button onClick={() => setStep(0)} disabled={busy}>上一步</Button>
              <Button type="primary" loading={busy} onClick={() => void runPreview(2)}>校验并预览行数据</Button>
            </>
          )}
          {step === 2 && (
            <>
              <Button onClick={() => setStep(1)} disabled={busy}>返回调整</Button>
              <Button
                type="primary"
                loading={busy}
                disabled={!preview || preview.total_rows === 0 || (!partialSuccess && preview.invalid_rows > 0)}
                onClick={() => void runConfirm()}
              >
                确认导入
              </Button>
            </>
          )}
        </Space>
      }
    >
      <Space direction="vertical" size={16} style={{ width: '100%' }}>
        <Steps
          size="small"
          current={step}
          items={[
            { title: '上传文件' },
            { title: '工作表与映射' },
            { title: '校验预览' },
            { title: '导入结果' },
          ]}
        />
        {step === 0 && (
          <Space direction="vertical" size={12} style={{ width: '100%' }}>
            <Space wrap>
              <Button size="small" icon={<DownloadOutlined />} onClick={() => void handleDownloadTemplate('xlsx')}>
                下载原生双表 XLSX 模板
              </Button>
              <Button size="small" icon={<DownloadOutlined />} onClick={() => void handleDownloadTemplate('csv')}>
                下载 CSV 模板
              </Button>
            </Space>
            <FileDropQueue
              accept=".xlsx,.csv,.xmind"
              multiple={false}
              maxSizeBytes={10 * 1024 * 1024}
              title="点击选择或拖拽 XLSX / CSV / XMind 用例文件"
              hint="仅支持 .xlsx（推荐原生双表无损格式）、.csv（UTF-8/GB18030）与 .xmind；不支持旧版 .xls"
              items={files}
              onAddFiles={(added) =>
                setFiles([{ uid: `${added[0].name}-${Date.now()}`, file: added[0], status: 'pending' }])
              }
              onRemove={() => setFiles([])}
            />
          </Space>
        )}
        {step === 1 && preview && (
          <TestCaseImportConfigStep
            preview={preview}
            suites={suites}
            sheetName={sheetName}
            onSheetChange={(val) => {
              setSheetName(val);
              void runPreview(1, { sheet: val, customMapping: {} });
            }}
            targetSuiteId={targetSuiteId}
            onTargetSuiteChange={setTargetSuiteId}
            duplicateStrategy={duplicateStrategy}
            onDuplicateStrategyChange={setDuplicateStrategy}
            partialSuccess={partialSuccess}
            onPartialSuccessChange={setPartialSuccess}
            mapping={mapping}
            onMappingChange={(h, val) => setMapping((prev) => ({ ...prev, [h]: val }))}
          />
        )}
        {step === 2 && preview && <TestCaseImportPreviewStep preview={preview} />}
        {step === 3 && result && <TestCaseImportResultStep result={result} />}
      </Space>
    </Modal>
  );
}
