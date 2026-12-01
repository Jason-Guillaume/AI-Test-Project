"""AI 评测统一 REST API 路由（LLM / Agent / RAG / ASR / Speaker / FunASR / AI Security）。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import AuthContext, get_auth_context
from app.modules.ai_evaluation.service import AiEvaluationService
from app.modules.execution.schemas import TestRunOut

router = APIRouter(tags=["ai_evaluation"])


class EvalDatasetCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    dataset_type: Literal["llm", "agent", "rag", "asr", "speaker", "security"]
    description: str = ""
    has_ground_truth: bool = True


class EvalDatasetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    name: str
    dataset_type: str
    description: str
    has_ground_truth: bool
    created_at: datetime


class EvalSampleCreate(BaseModel):
    input_text: str = ""
    reference_text: str | None = None
    audio_artifact_id: int | None = None
    audio_duration_sec: float | None = None
    rttm_reference: list[dict[str, Any]] | None = None
    expected_json: dict[str, Any] | None = None


class EvalSampleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    dataset_id: int
    input_text: str
    reference_text: str | None = None
    audio_duration_sec: float | None = None
    rttm_reference: list[dict[str, Any]] | None = None
    expected_json: dict[str, Any] | None = None
    created_at: datetime


class RunEvalRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    predictions: list[dict[str, Any]] = Field(default_factory=list)
    strip_punctuation: bool = True
    itn: bool = False
    funasr_params: dict[str, Any] | None = None
    param_version: str = "v1"


class AsrExperimentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    dataset_id: int
    name: str
    provider: str
    param_version: str
    params_json: dict[str, Any]
    run_id: int | None = None
    avg_cer: float | None = None
    avg_wer: float | None = None
    avg_rtf: float | None = None
    avg_der: float | None = None
    created_at: datetime


@router.get("/projects/{project_id}/ai-eval/datasets", response_model=list[EvalDatasetOut])
def list_datasets(
    project_id: int,
    dataset_type: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> list[EvalDatasetOut]:
    return [EvalDatasetOut.model_validate(d) for d in AiEvaluationService.list_datasets(db, auth, project_id, dataset_type=dataset_type)]


@router.post("/projects/{project_id}/ai-eval/datasets", response_model=EvalDatasetOut, status_code=status.HTTP_201_CREATED)
def create_dataset(project_id: int, body: EvalDatasetCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> EvalDatasetOut:
    return EvalDatasetOut.model_validate(AiEvaluationService.create_dataset(db, auth, project_id, body.model_dump()))


@router.get("/projects/{project_id}/ai-eval/datasets/{dataset_id}/samples", response_model=list[EvalSampleOut])
def list_samples(project_id: int, dataset_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[EvalSampleOut]:
    return [EvalSampleOut.model_validate(s) for s in AiEvaluationService.list_samples(db, auth, project_id, dataset_id)]


@router.post("/projects/{project_id}/ai-eval/datasets/{dataset_id}/samples", response_model=EvalSampleOut, status_code=status.HTTP_201_CREATED)
def add_sample(project_id: int, dataset_id: int, body: EvalSampleCreate, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> EvalSampleOut:
    return EvalSampleOut.model_validate(AiEvaluationService.add_sample(db, auth, project_id, dataset_id, body.model_dump()))


@router.post("/projects/{project_id}/ai-eval/datasets/{dataset_id}/run", response_model=TestRunOut)
def run_evaluation(project_id: int, dataset_id: int, body: RunEvalRequest, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> TestRunOut:
    return AiEvaluationService.run_evaluation(
        db,
        auth,
        project_id,
        dataset_id,
        name=body.name,
        predictions=body.predictions,
        strip_punctuation=body.strip_punctuation,
        itn=body.itn,
        funasr_params=body.funasr_params,
        param_version=body.param_version,
    )


@router.get("/projects/{project_id}/ai-eval/funasr-experiments", response_model=list[AsrExperimentOut])
def list_funasr_experiments(project_id: int, auth: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> list[AsrExperimentOut]:
    return [AsrExperimentOut.model_validate(e) for e in AiEvaluationService.list_funasr_experiments(db, auth, project_id)]
