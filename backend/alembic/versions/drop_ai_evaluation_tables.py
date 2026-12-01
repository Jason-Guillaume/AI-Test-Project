"""移除已下线的 AI/ASR/说话人评测表（保持历史迁移链完整不可变）。

Revision ID: drop_ai_evaluation_tables
Revises: 0003_p4_p5_ai
Create Date: 2026-12-01 13:33:00
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "drop_ai_evaluation_tables"
down_revision: str | Sequence[str] | None = "0004_agent_runtime_governance"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """删除违禁 AI/ASR/FunASR 评测相关表，使物理库表与 ORM 元数据严格一致。"""
    op.drop_index(op.f("ix_eval_samples_project_id"), table_name="eval_samples")
    op.drop_index(op.f("ix_eval_samples_dataset_id"), table_name="eval_samples")
    op.drop_table("eval_samples")

    op.drop_index(op.f("ix_asr_param_experiments_project_id"), table_name="asr_param_experiments")
    op.drop_index(op.f("ix_asr_param_experiments_dataset_id"), table_name="asr_param_experiments")
    op.drop_table("asr_param_experiments")

    op.drop_index(op.f("ix_eval_datasets_project_id"), table_name="eval_datasets")
    op.drop_index(op.f("ix_eval_datasets_dataset_type"), table_name="eval_datasets")
    op.drop_table("eval_datasets")


def downgrade() -> None:
    """可逆回滚：重建原 0003 迁移中定义的 3 张评测表。"""
    op.create_table(
        "eval_datasets",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("dataset_type", sa.String(length=32), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("has_ground_truth", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_eval_datasets_dataset_type"), "eval_datasets", ["dataset_type"], unique=False)
    op.create_index(op.f("ix_eval_datasets_project_id"), "eval_datasets", ["project_id"], unique=False)

    op.create_table(
        "asr_param_experiments",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("dataset_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("provider", sa.String(length=40), nullable=False),
        sa.Column("param_version", sa.String(length=40), nullable=False),
        sa.Column("params_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("avg_cer", sa.Float(), nullable=True),
        sa.Column("avg_wer", sa.Float(), nullable=True),
        sa.Column("avg_rtf", sa.Float(), nullable=True),
        sa.Column("avg_der", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["dataset_id"], ["eval_datasets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["run_id"], ["test_runs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_asr_param_experiments_dataset_id"), "asr_param_experiments", ["dataset_id"], unique=False)
    op.create_index(op.f("ix_asr_param_experiments_project_id"), "asr_param_experiments", ["project_id"], unique=False)

    op.create_table(
        "eval_samples",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("dataset_id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("input_text", sa.Text(), nullable=False),
        sa.Column("reference_text", sa.Text(), nullable=True),
        sa.Column("audio_artifact_id", sa.Integer(), nullable=True),
        sa.Column("audio_duration_sec", sa.Float(), nullable=True),
        sa.Column("rttm_reference", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("expected_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["audio_artifact_id"], ["artifacts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["dataset_id"], ["eval_datasets.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_eval_samples_dataset_id"), "eval_samples", ["dataset_id"], unique=False)
    op.create_index(op.f("ix_eval_samples_project_id"), "eval_samples", ["project_id"], unique=False)
