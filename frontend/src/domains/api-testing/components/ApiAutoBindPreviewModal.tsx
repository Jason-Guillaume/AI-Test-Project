/**
 * 接口用例安全自动匹配预览弹窗：默认保留原用例类型与已有绑定、展示证据层级与竞争歧义、校验 preview_digest 防漂移并汇总执行结果。
 */
import { Alert, Button, Modal, Result, Space, Statistic, Switch, Table, Tag, Typography } from 'antd';
import axios from 'axios';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ApiAutoBindCandidatesTable } from '@/domains/api-testing/components/ApiAutoBindCandidatesTable';
import { apiMatchingApi } from '@/domains/test-management/api/apiMatchingApi';
import { getErrorMessage } from '@/shared/api/httpClient';
import type { Schemas } from '@/shared/api/types';
import { ErrorState } from '@/shared/components/StateViews';

export interface AutoBindScope {
  api_definition_id?: number;
  case_ids?: number[];
  suite_id?: number;
  include_descendants?: boolean;
  titleLabel: string;
}

interface ApiAutoBindPreviewModalProps {
  projectId: number;
  open: boolean;
  scope: AutoBindScope | null;
  onClose: () => void;
  onApplied?: () => void;
}

function buildInitialSelection(candidates: Schemas['AutoBindCandidateOut'][]): Set<number> {
  const next = new Set<number>();
  for (const c of candidates) {
    // 歧义竞争项与仅前置条件命中项默认不勾选，必须由用户显式复核勾选
    if (!c.is_ambiguous && (c.proposed_action === 'bind' || c.proposed_action === 'rebind')) {
      next.add(c.case_id);
    }
  }
  return next;
}

export function ApiAutoBindPreviewModal({ projectId, open, scope, onClose, onApplied }: ApiAutoBindPreviewModalProps) {
  const seqRef = useRef(0);
  const [setCaseTypeApi, setSetCaseTypeApi] = useState(false);
  const [overwriteExisting, setOverwriteExisting] = useState(false);
  const [normalizeFallback, setNormalizeFallback] = useState(false);
  const [loading, setLoading] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [conflictMsg, setConflictMsg] = useState<string | null>(null);
  const [preview, setPreview] = useState<Schemas['AutoBindApisPreviewOut'] | null>(null);
  const [result, setResult] = useState<Schemas['AutoBindApisOut'] | null>(null);
  const [checkedIds, setCheckedIds] = useState<Set<number>>(() => new Set());
  const [chosenTargets, setChosenTargets] = useState<Record<number, number>>({});

  const loadPreview = useCallback(async () => {
    if (!open || !scope) return;
    const seq = ++seqRef.current;
    setLoading(true);
    setError(null);
    setConflictMsg(null);
    setResult(null);
    try {
      const data = await apiMatchingApi.previewAutoBindApis(projectId, {
        api_definition_id: scope.api_definition_id,
        case_ids: scope.case_ids && scope.case_ids.length > 0 ? scope.case_ids : undefined,
        suite_id: scope.suite_id,
        include_descendants: scope.include_descendants ?? true,
        set_case_type_api: setCaseTypeApi,
        overwrite_existing: overwriteExisting,
        normalize_route_fallback: normalizeFallback,
      });
      if (seq !== seqRef.current) return;
      setPreview(data);
      setCheckedIds(buildInitialSelection(data.candidates ?? []));
      setChosenTargets({});
    } catch (err) {
      if (seq === seqRef.current) setError(err);
    } finally {
      if (seq === seqRef.current) setLoading(false);
    }
  }, [open, scope, projectId, setCaseTypeApi, overwriteExisting, normalizeFallback]);

  useEffect(() => {
    if (!open) {
      seqRef.current += 1;
      setSetCaseTypeApi(false); setOverwriteExisting(false); setNormalizeFallback(false);
      setPreview(null); setResult(null); setError(null); setConflictMsg(null);
      setCheckedIds(new Set()); setChosenTargets({});
      return;
    }
    void loadPreview();
  }, [open, loadPreview]);

  const selectedBindings = useMemo(() => {
    const items: Schemas['SelectedApiBinding'][] = [];
    for (const cand of preview?.candidates ?? []) {
      if (!checkedIds.has(cand.case_id)) continue;
      const targetApiId = chosenTargets[cand.case_id] ?? cand.matched_api_definition_id;
      if (targetApiId) items.push({ case_id: cand.case_id, api_definition_id: targetApiId });
    }
    return items;
  }, [preview, checkedIds, chosenTargets]);

  const handleToggleCase = (caseId: number, checked: boolean) => {
    setCheckedIds((prev) => {
      const next = new Set(prev);
      if (checked) next.add(caseId);
      else next.delete(caseId);
      return next;
    });
  };

  const handleSelectCompeting = (caseId: number, apiId: number) => {
    setChosenTargets((prev) => ({ ...prev, [caseId]: apiId }));
    setCheckedIds((prev) => new Set(prev).add(caseId));
  };

  const handleConfirm = async () => {
    if (!scope || !preview || confirming || selectedBindings.length === 0) return;
    setConfirming(true);
    setConflictMsg(null);
    try {
      const res = await apiMatchingApi.confirmAutoBindApis(projectId, {
        api_definition_id: scope.api_definition_id,
        case_ids: scope.case_ids && scope.case_ids.length > 0 ? scope.case_ids : undefined,
        suite_id: scope.suite_id,
        include_descendants: scope.include_descendants ?? true,
        set_case_type_api: setCaseTypeApi,
        overwrite_existing: overwriteExisting,
        normalize_route_fallback: normalizeFallback,
        preview_digest: preview.preview_digest,
        selected_bindings: selectedBindings,
      });
      setResult(res);
      onApplied?.();
    } catch (err) {
      const status = axios.isAxiosError(err) ? err.response?.status : undefined;
      const msg = getErrorMessage(err, '自动绑定确认失败');
      if (status === 409 || status === 400) setConflictMsg(`${msg}。请点击「重新预览」获取最新匹配快照后再确认。`);
      else setError(err);
    } finally {
      setConfirming(false);
    }
  };

  return (
    <Modal
      title={`安全自动匹配接口 — ${scope?.titleLabel ?? ''}`}
      open={open}
      width={1060}
      onCancel={onClose}
      destroyOnHidden
      footer={
        result ? (
          <Button type="primary" onClick={onClose}>完成并关闭</Button>
        ) : (
          <Space>
            <Button onClick={onClose} disabled={confirming}>取消</Button>
            <Button onClick={() => void loadPreview()} loading={loading} disabled={confirming}>重新预览</Button>
            <Button
              type="primary"
              loading={confirming}
              disabled={loading || Boolean(error) || Boolean(conflictMsg) || !preview?.preview_digest || selectedBindings.length === 0}
              onClick={() => void handleConfirm()}
            >
              确认应用 ({selectedBindings.length})
            </Button>
          </Space>
        )
      }
    >
      {result ? (
        <Space direction="vertical" size={14} style={{ width: '100%' }}>
          <Result
            status={result.failed > 0 || result.stale > 0 || result.unresolved > 0 ? 'warning' : 'success'}
            title={`自动绑定执行完成：实际更新 ${result.updated} 条`}
            subTitle={`扫描 ${result.scanned} 条，命中待应用 ${result.matched} 条，跳过已绑定 ${result.already_bound} 条`}
          />
          <div className="atp-metrics atp-surface">
            <Statistic title="命中提交" value={result.matched} />
            <Statistic title="实际更新" value={result.updated} />
            <Statistic title="跳过已绑" value={result.already_bound} />
            <Statistic title="快照过期" value={result.stale} />
            <Statistic title="接口失效" value={result.unresolved} />
            <Statistic title="失败明细" value={result.failed} />
          </div>
          {(result.failures?.length ?? 0) > 0 && (
            <Table<Schemas['AutoBindFailureItem']>
              size="small"
              rowKey={(r) => `${r.case_id}-${r.code}`}
              pagination={false}
              dataSource={result.failures}
              columns={[
                { title: '用例 ID', dataIndex: 'case_id', width: 95 },
                { title: '状态码', dataIndex: 'code', width: 180, render: (v: string) => <Tag color="error">{v}</Tag> },
                { title: '说明', dataIndex: 'reason' },
              ]}
            />
          )}
        </Space>
      ) : error ? (
        <ErrorState error={error} onRetry={() => void loadPreview()} title="匹配预览加载失败" />
      ) : (
        <Space direction="vertical" size={12} style={{ width: '100%' }}>
          <Space wrap size={16}>
            <Space size={6}>
              <Switch size="small" checked={setCaseTypeApi} disabled={loading || confirming} onChange={setSetCaseTypeApi} />
              <Typography.Text>同步将命中用例类型设为 api（默认关闭）</Typography.Text>
            </Space>
            <Space size={6}>
              <Switch size="small" checked={overwriteExisting} disabled={loading || confirming} onChange={setOverwriteExisting} />
              <Typography.Text>覆盖已有主接口绑定（默认跳过）</Typography.Text>
            </Space>
            <Space size={6}>
              <Switch size="small" checked={normalizeFallback} disabled={loading || confirming} onChange={setNormalizeFallback} />
              <Typography.Text>允许大小写/尾斜杠归一化兜底</Typography.Text>
            </Space>
          </Space>
          {conflictMsg && <Alert type="error" showIcon message="预览快照已漂移（HTTP 409）" description={conflictMsg} />}
          {preview && (
            <div className="atp-metrics atp-surface">
              <Statistic title="扫描用例" value={preview.scanned} />
              <Statistic title="明确命中" value={preview.matched} />
              <Statistic title="保留已绑" value={preview.already_bound} />
              <Statistic title="歧义竞争" value={preview.ambiguous} />
              <Statistic title="仅前置命中" value={preview.precondition_only} />
              <Statistic title="未命中" value={preview.unmatched} />
            </div>
          )}
          <ApiAutoBindCandidatesTable
            candidates={preview?.candidates ?? []}
            loading={loading}
            checkedCaseIds={checkedIds}
            chosenTargetByCase={chosenTargets}
            onToggleCase={handleToggleCase}
            onSelectCompetingApi={handleSelectCompeting}
          />
          {preview?.preview_digest && (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              快照锁定摘要：<Tag>{preview.preview_digest.slice(0, 12)}</Tag>（仅提交您勾选的用例变更）
            </Typography.Text>
          )}
        </Space>
      )}
    </Modal>
  );
}
