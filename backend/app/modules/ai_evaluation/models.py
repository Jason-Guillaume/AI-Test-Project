"""AI 评测统一 ORM 模型（3 张表：评测数据集、样本、FunASR 参数调优实验）。

执行与结果完全复用统一 jobs / test_runs / test_results / artifacts / reports，
彻底终结旧系统仅 ASR 评测就建 36 张表的膨胀历史。
"""
from __future__ import annotations

from datetime import UTC, datetime
from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


class EvalDataset(Base):
    """统一 AI 评测数据集（llm / agent / rag / asr / speaker / security）。"""

    __tablename__ = "eval_datasets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    dataset_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)  # llm/agent/rag/asr/speaker/security
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    has_ground_truth: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class EvalSample(Base):
    """评测样本表（统一承载文本 Prompt、标准答案、RAG 预期文档、音频元数据、RTTM 说话人段与安全攻击载荷）。"""

    __tablename__ = "eval_samples"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dataset_id: Mapped[int] = mapped_column(ForeignKey("eval_datasets.id", ondelete="CASCADE"), nullable=False, index=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    input_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    reference_text: Mapped[str | None] = mapped_column(Text, nullable=True)  # 标准答案（为空时禁止计算虚假 CER/WER）
    audio_artifact_id: Mapped[int | None] = mapped_column(ForeignKey("artifacts.id", ondelete="SET NULL"), nullable=True)
    audio_duration_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    rttm_reference: Mapped[list | None] = mapped_column(JSONB, nullable=True)  # [{"speaker": "S1", "start": 0.0, "end": 2.5}]
    expected_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)  # 预期工具/JSON Schema/期望命中文档 ID/安全预期拦截
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class AsrParamExperiment(Base):
    """FunASR 参数调优实验表（VAD / ASR / 标点 / CAM++ / 说话人阈值 / Batch Size 版本对比）。"""

    __tablename__ = "asr_param_experiments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    dataset_id: Mapped[int] = mapped_column(ForeignKey("eval_datasets.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    provider: Mapped[str] = mapped_column(String(40), nullable=False, default="funasr")  # funasr/step_asr/openai_audio/custom
    param_version: Mapped[str] = mapped_column(String(40), nullable=False, default="v1")
    params_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)  # vad/asr/punc/cam++/speaker_threshold/batch_size
    run_id: Mapped[int | None] = mapped_column(ForeignKey("test_runs.id", ondelete="SET NULL"), nullable=True)
    avg_cer: Mapped[float | None] = mapped_column(Float, nullable=True)
    avg_wer: Mapped[float | None] = mapped_column(Float, nullable=True)
    avg_rtf: Mapped[float | None] = mapped_column(Float, nullable=True)
    avg_der: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
