/**
 * 多文件多工作表测试用例导入状态与防漂移（preview_digest）控制 Hook。
 */
import { useQueryClient } from '@tanstack/react-query';
import { App } from 'antd';
import axios from 'axios';
import { useMemo, useRef, useState } from 'react';
import { testManagementApi } from '@/domains/test-management/api/testManagementApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import { queryKeys } from '@/shared/api/queryKeys';
import type { Schemas } from '@/shared/api/types';
import type { QueuedFileItem } from '@/shared/components/FileDropQueue';

const resolveSelectedSheets = (data: Schemas['ImportPreviewOut']): string[] =>
  data.selected_sheets?.length ? data.selected_sheets : data.selected_sheet ? [data.selected_sheet] : [];

function buildSheetMappingsPayload(
  sheetPreviews: Schemas['ImportSheetPreviewOut'][],
  draftMap: Record<string, Record<string, string>>,
): Record<string, Record<string, string>> | undefined {
  if (sheetPreviews.length === 0) return undefined;
  const result: Record<string, Record<string, string>> = {};
  for (const sp of sheetPreviews) {
    const cur = draftMap[sp.sheet_name] ?? sp.applied_mapping ?? {};
    result[sp.sheet_name] = Object.fromEntries((sp.headers ?? []).map((h) => [h, cur[h] ?? '']));
  }
  return result;
}

export function useCaseImportQueue(projectId: number, defaultSuiteId?: number) {
  const { message } = App.useApp();
  const queryClient = useQueryClient();
  const requestSeqRef = useRef(0);

  const [step, setStep] = useState(0);
  const [files, setFiles] = useState<QueuedFileItem[]>([]);
  const [activeUid, setActiveUid] = useState<string | null>(null);
  const [sheetNames, setSheetNames] = useState<string[]>([]);
  const [manualHeaderRows, setManualHeaderRows] = useState<Record<string, number>>({});
  const [draftHeaderRows, setDraftHeaderRows] = useState<Record<string, number | undefined>>({});
  const [sheetFieldMappings, setSheetFieldMappings] = useState<Record<string, Record<string, string>>>({});
  const [useSheetAsSuite, setUseSheetAsSuite] = useState(true);
  const [defaultCaseType, setDefaultCaseType] = useState<'manual' | 'api' | 'web' | 'script' | 'scenario'>('manual');
  const [autoBindApi, setAutoBindApi] = useState(false);
  const [targetSuiteId, setTargetSuiteId] = useState<number | undefined>(defaultSuiteId);
  const [duplicateStrategy, setDuplicateStrategy] = useState<'skip' | 'overwrite' | 'create_new'>('skip');
  const [partialSuccess, setPartialSuccess] = useState(false);
  const [preview, setPreview] = useState<Schemas['ImportPreviewOut'] | null>(null);
  const [result, setResult] = useState<Schemas['ImportConfirmOut'] | null>(null);
  const [digestStale, setDigestStale] = useState(false);
  const [digestConflictMsg, setDigestConflictMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const activeItem = useMemo(() => files.find((f) => f.uid === activeUid) ?? files.find((f) => f.status !== 'done') ?? files[0] ?? null, [files, activeUid]);
  const nextPendingItem = useMemo(() => files.find((f) => f.uid !== activeItem?.uid && (f.status === 'pending' || f.status === 'error')) ?? null, [files, activeItem]);
  const needsMapping = !!preview && preview.file_format !== 'xmind' && !preview.is_native_format;
  const sheetsMissingTitle = useMemo(() => {
    if (!needsMapping) return [];
    return (preview?.sheet_previews ?? [])
      .filter((sp) => !Object.values(sheetFieldMappings[sp.sheet_name] ?? sp.applied_mapping ?? {}).includes('title'))
      .map((sp) => sp.sheet_name || '默认');
  }, [needsMapping, preview, sheetFieldMappings]);

  const resetParseState = () => {
    requestSeqRef.current += 1;
    setSheetNames([]);
    setManualHeaderRows({});
    setDraftHeaderRows({});
    setSheetFieldMappings({});
    setPreview(null);
    setResult(null);
    setDigestStale(false);
    setDigestConflictMsg(null);
    setBusy(false);
  };

  const resetAll = () => {
    setStep(0);
    setFiles([]);
    setActiveUid(null);
    resetParseState();
    setUseSheetAsSuite(true);
    setDefaultCaseType('manual');
    setAutoBindApi(false);
    setTargetSuiteId(defaultSuiteId);
    setDuplicateStrategy('skip');
    setPartialSuccess(false);
  };

  const updateFileStatus = (uid: string, status: QueuedFileItem['status'], detail?: string) =>
    setFiles((prev) => prev.map((it) => (it.uid === uid ? { ...it, status, detail } : it)));

  const runPreview = async (
    nextStep: number,
    opts?: { fileItem?: QueuedFileItem; sheets?: string[]; nextHeaderRows?: Record<string, number>; nextMappings?: Record<string, Record<string, string>>; submitMapping?: boolean },
  ) => {
    const targetItem = opts?.fileItem ?? activeItem;
    if (!targetItem) return;
    const seq = ++requestSeqRef.current;
    setBusy(true);
    updateFileStatus(targetItem.uid, 'processing', '解析预览中...');
    try {
      const targetSheets = opts?.sheets ?? sheetNames;
      const targetHeaderRows = opts?.nextHeaderRows ?? manualHeaderRows;
      const mappingMap = opts?.nextMappings ?? sheetFieldMappings;
      const submittedPerSheet = opts?.submitMapping && needsMapping
        ? buildSheetMappingsPayload(preview?.sheet_previews ?? [], mappingMap)
        : undefined;
      const data = await testManagementApi.previewImportCases(projectId, targetItem.file, {
        sheet_names: targetSheets.length > 0 ? targetSheets : undefined,
        sheet_header_rows: Object.keys(targetHeaderRows).length > 0 ? targetHeaderRows : undefined,
        sheet_field_mappings: submittedPerSheet,
        use_sheet_as_suite: useSheetAsSuite,
        default_case_type: defaultCaseType,
        auto_bind_api: autoBindApi,
        duplicate_strategy: duplicateStrategy,
      });
      if (seq !== requestSeqRef.current) return;
      setPreview(data);
      setSheetNames(resolveSelectedSheets(data));
      const nextDraftRows: Record<string, number | undefined> = {};
      const nextMap: Record<string, Record<string, string>> = {};
      for (const sp of data.sheet_previews ?? []) {
        nextDraftRows[sp.sheet_name] = sp.header_row;
        nextMap[sp.sheet_name] = { ...(sp.applied_mapping ?? {}) };
      }
      setDraftHeaderRows(nextDraftRows);
      setManualHeaderRows(targetHeaderRows);
      setSheetFieldMappings(nextMap);
      setDigestStale(false);
      setDigestConflictMsg(null);
      updateFileStatus(targetItem.uid, 'pending', `已预览 ${data.total_rows} 行`);
      setStep(nextStep);
    } catch (err) {
      if (seq !== requestSeqRef.current) return;
      const msg = getErrorMessage(err, '解析预览失败');
      updateFileStatus(targetItem.uid, 'error', msg);
      message.error(msg);
    } finally {
      if (seq === requestSeqRef.current) setBusy(false);
    }
  };

  const runConfirm = async () => {
    if (!activeItem || !preview || busy) return;
    const seq = ++requestSeqRef.current;
    setBusy(true);
    updateFileStatus(activeItem.uid, 'processing', '正在导入...');
    try {
      const res = await testManagementApi.confirmImportCases(projectId, activeItem.file, {
        sheet_names: sheetNames.length > 0 ? sheetNames : undefined,
        sheet_header_rows: Object.keys(manualHeaderRows).length > 0 ? manualHeaderRows : undefined,
        sheet_field_mappings: needsMapping ? buildSheetMappingsPayload(preview.sheet_previews ?? [], sheetFieldMappings) : undefined,
        use_sheet_as_suite: useSheetAsSuite,
        default_case_type: defaultCaseType,
        auto_bind_api: autoBindApi,
        duplicate_strategy: duplicateStrategy,
        partial_success: partialSuccess,
        default_suite_id: targetSuiteId ?? null,
        preview_digest: preview.preview_digest,
      });
      if (seq !== requestSeqRef.current) return;
      setResult(res);
      updateFileStatus(activeItem.uid, 'done', `新增 ${res.created} / 更新 ${res.updated} / 跳过 ${res.skipped} / 失败 ${res.failed}`);
      setStep(3);
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-cases'] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.testManagement.suites(projectId) });
      void queryClient.invalidateQueries({ queryKey: ['project', projectId, 'test-suites-tree'] });
    } catch (err) {
      if (seq !== requestSeqRef.current) return;
      const status = axios.isAxiosError(err) ? err.response?.status : undefined;
      const msg = getErrorMessage(err, '确认导入失败');
      if (status === 409 || (status === 400 && (msg.includes('摘要') || msg.includes('预览') || msg.includes('digest')))) {
        setDigestConflictMsg(msg);
        updateFileStatus(activeItem.uid, 'pending', '预览快照已过期，需重新预览');
      } else {
        updateFileStatus(activeItem.uid, 'error', msg);
        message.error(msg);
      }
    } finally {
      if (seq === requestSeqRef.current) setBusy(false);
    }
  };

  return {
    step, setStep, files, setFiles, activeUid, setActiveUid, activeItem, nextPendingItem,
    sheetNames, setSheetNames, manualHeaderRows, draftHeaderRows, setDraftHeaderRows,
    sheetFieldMappings, setSheetFieldMappings, useSheetAsSuite, setUseSheetAsSuite,
    defaultCaseType, setDefaultCaseType, autoBindApi, setAutoBindApi,
    targetSuiteId, setTargetSuiteId, duplicateStrategy, setDuplicateStrategy,
    partialSuccess, setPartialSuccess, preview, result,
    digestStale, setDigestStale, digestConflictMsg, busy, sheetsMissingTitle,
    resetParseState, resetAll, runPreview, runConfirm,
  };
}
