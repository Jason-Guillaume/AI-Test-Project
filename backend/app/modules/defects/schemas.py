"""缺陷管理与飞书受控分享 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

DefectStatus = Literal["待确认", "处理中", "已修复", "已关闭", "已拒绝"]


class DefectCreate(BaseModel):
    title: str = Field(..., min_length=2, max_length=255)
    module_name: str = ""
    category: Literal["functional", "api", "ui", "security", "performance"] = "functional"
    severity: Literal["critical", "high", "medium", "low"] = "medium"
    priority: Literal["P0", "P1", "P2", "P3"] = "P2"
    reproduction_steps: str = ""
    actual_result: str = ""
    expected_result: str = ""
    api_evidence: dict[str, Any] | None = None
    assignee_user_id: int | None = None
    linked_run_id: int | None = None
    linked_result_id: int | None = None


class DefectUpdate(BaseModel):
    title: str | None = None
    module_name: str | None = None
    category: Literal["functional", "api", "ui", "security", "performance"] | None = None
    severity: Literal["critical", "high", "medium", "low"] | None = None
    priority: Literal["P0", "P1", "P2", "P3"] | None = None
    status: DefectStatus | None = None
    reproduction_steps: str | None = None
    actual_result: str | None = None
    expected_result: str | None = None
    fix_record: str | None = None
    assignee_user_id: int | None = None


class DefectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    defect_key: str
    title: str
    module_name: str
    category: str
    severity: str
    priority: str
    status: str
    reproduction_steps: str
    actual_result: str
    expected_result: str
    api_evidence: dict[str, Any] | None = None
    fix_record: str
    assignee_user_id: int | None = None
    linked_run_id: int | None = None
    linked_result_id: int | None = None
    created_at: datetime
    updated_at: datetime


class DefectCommentCreate(BaseModel):
    content: str = Field(..., min_length=1, max_length=4000)


class DefectCommentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    defect_id: int
    author_name: str
    content: str
    is_system_event: bool
    created_at: datetime


class DefectShareCreate(BaseModel):
    title: str = Field(..., min_length=2, max_length=200)
    defect_ids: list[int] = Field(..., min_length=1)
    expires_hours: int = Field(default=72, ge=1, le=720)
    require_review_before_writeback: bool = True
    feishu_webhook_url: str | None = None


class DefectShareBatchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    title: str
    share_token: str
    require_review_before_writeback: bool
    expires_at: datetime
    revoked_at: datetime | None = None
    feishu_webhook_notified: bool
    created_at: datetime


class PublicSharedDefectItem(BaseModel):
    """匿名分享页仅暴露授权缺陷的安全字段，严禁包含内部凭据与其他项目信息。"""

    share_item_id: int
    defect_id: int
    defect_key: str
    title: str
    severity: str
    priority: str
    status: str
    reproduction_steps: str
    actual_result: str
    expected_result: str
    proposed_status: str | None = None
    proposed_fix_note: str = ""
    writeback_status: str = "none"


class PublicShareBatchView(BaseModel):
    title: str
    expires_at: datetime
    require_review_before_writeback: bool
    items: list[PublicSharedDefectItem]


class PublicShareFeedbackRequest(BaseModel):
    proposed_status: Literal["处理中", "已修复", "已拒绝"] = "已修复"
    fix_note: str = Field(..., min_length=1, max_length=2000)
    operator_name: str = Field(..., min_length=1, max_length=120)
    source: str = Field(default="feishu_share_page", max_length=64)


class ShareReviewDecision(BaseModel):
    approve: bool = True
