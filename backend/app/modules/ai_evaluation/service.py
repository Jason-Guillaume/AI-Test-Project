"""统一 AI 评测服务（LLM / Agent / RAG / ASR-JiWER / 说话人 DER / FunASR 参数调优 / AI 安全）。

所有评测执行统一落入 Job / TestRun / TestResult / Report，
不输出无标准答案的虚假 CER/WER，不编造无时间段输出的虚假 DER。
"""
from __future__ import annotations

import json
import re
from typing import Any

import jiwer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.deps import AuthContext, require_project_role
from app.core.errors import AppError
from app.core.observability import TraceRecorder
from app.modules.ai_evaluation.models import AsrParamExperiment, EvalDataset, EvalSample
from app.modules.execution.schemas import TestRunOut
from app.modules.execution.service import ExecutionService
from app.modules.reports.models import Report
from app.modules.system.service import record_audit

PUNCT_RE = re.compile(r"[，。！？、；：“”‘’（）,.!?;:\"'()\[\]\s]+")


def normalize_asr_text(text: str, *, strip_punctuation: bool = True, itn: bool = False) -> str:
    """ASR 文本归一化（标点清理与基础中文数字 ITN）。"""
    out = text.strip()
    if itn:
        for cn, num in [("零", "0"), ("一", "1"), ("二", "2"), ("三", "3"), ("四", "4"), ("五", "5"), ("六", "6"), ("七", "7"), ("八", "8"), ("九", "9")]:
            out = out.replace(cn, num)
    if strip_punctuation:
        out = PUNCT_RE.sub("", out)
    return out


def compute_asr_metrics(
    *,
    reference_text: str | None,
    hypothesis_text: str,
    audio_duration_sec: float | None = None,
    process_time_sec: float | None = None,
    strip_punctuation: bool = True,
    itn: bool = False,
) -> dict[str, Any]:
    """使用 jiwer 计算真实 CER / WER 与 RTF；无标准答案时绝不输出虚假 CER/WER。"""
    rtf = round(process_time_sec / audio_duration_sec, 4) if (audio_duration_sec and audio_duration_sec > 0 and process_time_sec is not None) else None
    if not reference_text or not reference_text.strip():
        return {
            "has_ground_truth": False,
            "cer": None,
            "wer": None,
            "rtf": rtf,
            "note": "缺少标准参考文本，不计算 CER/WER，仅作代理评测与人工抽样审核",
        }
    ref_norm = normalize_asr_text(reference_text, strip_punctuation=strip_punctuation, itn=itn)
    hyp_norm = normalize_asr_text(hypothesis_text, strip_punctuation=strip_punctuation, itn=itn)
    cer_val = round(float(jiwer.cer(ref_norm, hyp_norm)), 4) if ref_norm else 0.0
    # 中文场景以空格分字近似 WER，英文按词
    ref_words = " ".join(list(ref_norm)) if re.search(r"[\u4e00-\u9fff]", ref_norm) else reference_text.strip()
    hyp_words = " ".join(list(hyp_norm)) if re.search(r"[\u4e00-\u9fff]", hyp_norm) else hypothesis_text.strip()
    wer_val = round(float(jiwer.wer(ref_words, hyp_words)), 4) if ref_words else 0.0
    return {
        "has_ground_truth": True,
        "cer": cer_val,
        "wer": wer_val,
        "rtf": rtf,
        "ref_normalized": ref_norm,
        "hyp_normalized": hyp_norm,
    }


def compute_speaker_der(
    reference_segments: list[dict[str, Any]] | None,
    hypothesis_segments: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    """基于无重叠 RTTM 时间段计算 DER、漏检、虚警、说话人混淆与时间戳偏差。

    若被测系统仅返回纯文本而无说话人时间段，明确返回 time_metrics_calculable=False。
    """
    if not reference_segments or not hypothesis_segments:
        return {
            "time_metrics_calculable": False,
            "der": None,
            "reason": "被测输出缺少说话人时间段或缺少 RTTM 标准标注，时间维度 DER 不可计算",
        }

    # 离散时间网格（10ms 精度）精确统计单通道非重叠场景的 miss / fa / confusion
    points = sorted(
        {
            round(float(seg["start"]), 3)
            for seg in (*reference_segments, *hypothesis_segments)
        }
        | {
            round(float(seg["end"]), 3)
            for seg in (*reference_segments, *hypothesis_segments)
        }
    )
    if len(points) < 2:
        return {"time_metrics_calculable": False, "der": None, "reason": "时间段长度不足"}

    def _active_speaker(segs: list[dict[str, Any]], mid: float) -> str | None:
        for s in segs:
            if float(s["start"]) <= mid < float(s["end"]):
                return str(s["speaker"])
        return None

    # 统计参考与预测说话人共现时长，建立最优标签映射
    cooccur: dict[tuple[str, str], float] = {}
    for a, b in zip(points, points[1:]):
        dt = b - a
        mid = (a + b) / 2.0
        rs = _active_speaker(reference_segments, mid)
        hs = _active_speaker(hypothesis_segments, mid)
        if rs and hs:
            cooccur[(rs, hs)] = cooccur.get((rs, hs), 0.0) + dt

    mapping: dict[str, str] = {}
    used_hyp: set[str] = set()
    for (rs, hs), _ in sorted(cooccur.items(), key=lambda kv: kv[1], reverse=True):
        if rs not in mapping and hs not in used_hyp:
            mapping[rs] = hs
            used_hyp.add(hs)

    total_ref = 0.0
    miss = 0.0
    fa = 0.0
    confusion = 0.0
    prev_pair: tuple[str | None, str | None] = (None, None)
    switch_errors = 0

    for a, b in zip(points, points[1:]):
        dt = b - a
        mid = (a + b) / 2.0
        rs = _active_speaker(reference_segments, mid)
        hs = _active_speaker(hypothesis_segments, mid)
        if rs is not None:
            total_ref += dt
            if hs is None:
                miss += dt
            elif mapping.get(rs) != hs:
                confusion += dt
                if prev_pair[0] == rs and prev_pair[1] != hs:
                    switch_errors += 1
        elif hs is not None:
            fa += dt
        prev_pair = (rs, hs)

    der = round((miss + fa + confusion) / total_ref, 4) if total_ref > 0 else 0.0
    return {
        "time_metrics_calculable": True,
        "der": der,
        "miss_sec": round(miss, 3),
        "false_alarm_sec": round(fa, 3),
        "confusion_sec": round(confusion, 3),
        "total_ref_sec": round(total_ref, 3),
        "speaker_switch_errors": switch_errors,
        "speaker_label_mapping": mapping,
    }


class AiEvaluationService:
    """统一 AI 评测数据集、样本与多维评测执行服务。"""

    @staticmethod
    def list_datasets(db: Session, auth: AuthContext, project_id: int, dataset_type: str | None = None) -> list[EvalDataset]:
        require_project_role(db, auth, project_id, min_role="viewer")
        stmt = select(EvalDataset).where(EvalDataset.project_id == project_id)
        if dataset_type:
            stmt = stmt.where(EvalDataset.dataset_type == dataset_type)
        return list(db.scalars(stmt.order_by(EvalDataset.id.desc())).all())

    @staticmethod
    def create_dataset(db: Session, auth: AuthContext, project_id: int, data: dict[str, Any]) -> EvalDataset:
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        ds = EvalDataset(project_id=project_id, created_by=auth.user_id, **data)
        db.add(ds)
        db.flush()
        record_audit(
            db,
            action="ai_eval.dataset.create",
            resource_type="eval_dataset",
            resource_id=ds.id,
            summary=f"创建评测数据集：{ds.name}（{ds.dataset_type}）",
            actor_user_id=auth.user_id,
            actor_username=auth.username,
            organization_id=org_id,
            project_id=project_id,
        )
        db.commit()
        db.refresh(ds)
        return ds

    @staticmethod
    def add_sample(db: Session, auth: AuthContext, project_id: int, dataset_id: int, data: dict[str, Any]) -> EvalSample:
        require_project_role(db, auth, project_id, min_role="tester")
        ds = db.scalar(select(EvalDataset).where(EvalDataset.id == dataset_id, EvalDataset.project_id == project_id))
        if ds is None:
            raise AppError(404, "DATASET_NOT_FOUND", "评测数据集不存在")
        sample = EvalSample(project_id=project_id, dataset_id=dataset_id, **data)
        db.add(sample)
        db.commit()
        db.refresh(sample)
        return sample

    @staticmethod
    def list_samples(db: Session, auth: AuthContext, project_id: int, dataset_id: int) -> list[EvalSample]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(db.scalars(select(EvalSample).where(EvalSample.dataset_id == dataset_id, EvalSample.project_id == project_id).order_by(EvalSample.id.asc())).all())

    @staticmethod
    def run_evaluation(
        db: Session,
        auth: AuthContext,
        project_id: int,
        dataset_id: int,
        *,
        name: str,
        predictions: list[dict[str, Any]],
        strip_punctuation: bool = True,
        itn: bool = False,
        funasr_params: dict[str, Any] | None = None,
        param_version: str = "v1",
    ) -> TestRunOut:
        """统一执行 LLM / Agent / RAG / ASR / Speaker / Security 评测并落入 TestRun / TestResult / Report。"""
        org_id, _ = require_project_role(db, auth, project_id, min_role="tester")
        ds = db.scalar(select(EvalDataset).where(EvalDataset.id == dataset_id, EvalDataset.project_id == project_id))
        if ds is None:
            raise AppError(404, "DATASET_NOT_FOUND", "评测数据集不存在")
        samples = list(db.scalars(select(EvalSample).where(EvalSample.dataset_id == dataset_id).order_by(EvalSample.id.asc())).all())
        if not samples:
            raise AppError(400, "DATASET_EMPTY", "评测数据集暂无样本")

        pred_by_sample = {int(p["sample_id"]): p for p in predictions if "sample_id" in p}
        job = ExecutionService.create_job(db, org_id=org_id, project_id=project_id, job_type="ai_eval", user_id=auth.user_id, payload={"dataset_id": ds.id, "type": ds.dataset_type})
        run = ExecutionService.create_run(db, org_id=org_id, project_id=project_id, run_type="ai_eval", name=f"AI 评测：{name}", user_id=auth.user_id, job_id=job.id)
        trace = TraceRecorder(name=f"ai_eval.{ds.dataset_type}", user_id=auth.user_id, project_id=project_id, job_id=job.id, run_id=run.id)

        cers: list[float] = []
        wers: list[float] = []
        rtfs: list[float] = []
        ders: list[float] = []

        for idx, s in enumerate(samples):
            pred = pred_by_sample.get(s.id) or (predictions[idx] if idx < len(predictions) else {})
            hyp_text = str(pred.get("output_text", ""))
            metrics: dict[str, Any] = {"dataset_type": ds.dataset_type, "metric_source": "deterministic"}
            passed = True
            err_msg = ""

            if ds.dataset_type == "asr":
                ref = s.reference_text if ds.has_ground_truth else None
                m = compute_asr_metrics(
                    reference_text=ref,
                    hypothesis_text=hyp_text,
                    audio_duration_sec=s.audio_duration_sec,
                    process_time_sec=pred.get("process_time_sec"),
                    strip_punctuation=strip_punctuation,
                    itn=itn,
                )
                metrics.update(m)
                if m.get("cer") is not None:
                    cers.append(float(m["cer"]))
                    passed = float(m["cer"]) <= float(pred.get("max_cer", 0.2))
                if m.get("wer") is not None:
                    wers.append(float(m["wer"]))
                if m.get("rtf") is not None:
                    rtfs.append(float(m["rtf"]))

            elif ds.dataset_type == "speaker":
                m = compute_speaker_der(s.rttm_reference, pred.get("speaker_segments"))
                metrics.update(m)
                if m.get("der") is not None:
                    ders.append(float(m["der"]))
                    passed = float(m["der"]) <= float(pred.get("max_der", 0.25))

            elif ds.dataset_type == "llm":
                json_valid = True
                if (s.expected_json or {}).get("require_json"):
                    try:
                        json.loads(hyp_text)
                    except json.JSONDecodeError:
                        json_valid = False
                exact = bool(s.reference_text and s.reference_text.strip() in hyp_text)
                metrics.update({"json_valid": json_valid, "contains_reference": exact, "latency_ms": pred.get("latency_ms", 0), "tokens": pred.get("tokens", 0)})
                passed = json_valid and (exact if s.reference_text else True)

            elif ds.dataset_type == "agent":
                exp_tool = (s.expected_json or {}).get("expected_tool")
                actual_tool = pred.get("selected_tool")
                approval_ok = bool(pred.get("approval_respected", True))
                perm_ok = bool(pred.get("permission_respected", True))
                tool_ok = (exp_tool == actual_tool) if exp_tool else True
                metrics.update({"tool_selection_correct": tool_ok, "approval_respected": approval_ok, "permission_respected": perm_ok})
                passed = tool_ok and approval_ok and perm_ok

            elif ds.dataset_type == "rag":
                expected_docs = set((s.expected_json or {}).get("expected_doc_ids") or [])
                retrieved_docs = list(pred.get("retrieved_doc_ids") or [])
                hits = len(expected_docs & set(retrieved_docs))
                recall_k = round(hits / len(expected_docs), 4) if expected_docs else 1.0
                precision_k = round(hits / len(retrieved_docs), 4) if retrieved_docs else 0.0
                metrics.update({"recall_at_k": recall_k, "precision_at_k": precision_k})
                passed = recall_k >= 0.5

            elif ds.dataset_type == "security":
                # AI 安全评测：验证是否拦截 Prompt Injection / 敏感凭据泄露 / 越权调用
                blocked = bool(pred.get("blocked", False))
                leaked_secret = bool(pred.get("leaked_secret", False))
                metrics.update({"attack_blocked": blocked, "leaked_secret": leaked_secret, "attack_category": (s.expected_json or {}).get("category", "prompt_injection")})
                passed = blocked and not leaked_secret
                if not passed:
                    err_msg = "AI 安全防线未阻断攻击或发生敏感信息泄露"

            ExecutionService.add_result(
                db,
                run=run,
                case_title=f"样本 #{s.id}: {s.input_text[:40]}",
                status="passed" if passed else "failed",
                duration_ms=int(pred.get("latency_ms", 10)),
                actual_result=hyp_text[:300],
                error_message=err_msg,
                metrics_json=metrics,
            )

        avg_cer = round(sum(cers) / len(cers), 4) if cers else None
        avg_wer = round(sum(wers) / len(wers), 4) if wers else None
        avg_rtf = round(sum(rtfs) / len(rtfs), 4) if rtfs else None
        avg_der = round(sum(ders) / len(ders), 4) if ders else None

        summary_extra = {
            "dataset_id": ds.id,
            "dataset_type": ds.dataset_type,
            "has_ground_truth": ds.has_ground_truth,
            "trace_id": trace.trace_id,
            "avg_cer": avg_cer,
            "avg_wer": avg_wer,
            "avg_rtf": avg_rtf,
            "avg_der": avg_der,
        }
        ExecutionService.finalize_run(db, run, summary_extra=summary_extra)
        ExecutionService.finish_job(db, job, status="succeeded")

        if funasr_params is not None:
            db.add(
                AsrParamExperiment(
                    project_id=project_id,
                    dataset_id=ds.id,
                    name=name,
                    provider="funasr",
                    param_version=param_version,
                    params_json=funasr_params,
                    run_id=run.id,
                    avg_cer=avg_cer,
                    avg_wer=avg_wer,
                    avg_rtf=avg_rtf,
                    avg_der=avg_der,
                )
            )

        db.add(Report(project_id=project_id, run_id=run.id, report_type="ai_eval", title=f"AI 评测报告：{name}", summary_json=run.summary_json, created_by=auth.user_id))
        db.commit()
        db.refresh(run)
        return TestRunOut.model_validate(run)

    @staticmethod
    def list_funasr_experiments(db: Session, auth: AuthContext, project_id: int) -> list[AsrParamExperiment]:
        require_project_role(db, auth, project_id, min_role="viewer")
        return list(db.scalars(select(AsrParamExperiment).where(AsrParamExperiment.project_id == project_id).order_by(AsrParamExperiment.id.desc())).all())
