"""缺陷管理、批量操作、统计趋势与飞书受控分享 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

DefectStatus = Literal[
    "待确认",
    "已确认",
    "处理中",
    "待复测",
    "已修复",
    "已关闭",
    "已拒绝",
    "重新打开",
]
DefectCategory = Literal["functional", "api", "ui", "security", "performance"]
DefectSeverity = Literal["critical", "high", "medium", "low"]
DefectPriority = Literal["P0", "P1", "P2", "P3"]
DefectWorkflowAction = Literal["assign", "confirm", "start", "fix", "retest", "close", "reopen", "reject"]
ExternalAllowedStatus = Literal["已解决", "待复测", "已修复"]


class DefectCreate(BaseModel):
    title: str = Field(..., min_length=2, max_length=255)
    module_name: str = ""
    category: DefectCategory = "functional"
    severity: DefectSeverity = "medium"
    priority: DefectPriority = "P2"
    reproduction_steps: str = ""
    actual_result: str = ""
    expected_result: str = ""
    root_cause: str = ""
    api_evidence: dict[str, Any] | None = None
    assignee_user_id: int | None = None
    linked_case_id: int | None = None
    linked_plan_id: int | None = None
    linked_run_id: int | None = None
    linked_result_id: int | None = None


class DefectUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=255)
    module_name: str | None = None
    category: DefectCategory | None = None
    severity: DefectSeverity | None = None
    priority: DefectPriority | None = None
    status: DefectStatus | None = None
    reproduction_steps: str | None = None
    actual_result: str | None = None
    expected_result: str | None = None
    root_cause: str | None = None
    fix_record: str | None = None
    assignee_user_id: int | None = None
    linked_case_id: int | None = None
    linked_plan_id: int | None = None
    linked_run_id: int | None = None
    linked_result_id: int | None = None
    transition_comment: str | None = Field(default=None, max_length=2000)


class DefectTransitionRequest(BaseModel):
    action: DefectWorkflowAction
    assignee_user_id: int | None = None
    fix_record: str | None = None
    comment: str = Field(default="", max_length=2000)


class DefectBatchUpdateRequest(BaseModel):
    defect_ids: list[int] = Field(..., min_length=1, max_length=200)
    module_name: str | None = None
    category: DefectCategory | None = None
    severity: DefectSeverity | None = None
    priority: DefectPriority | None = None
    assignee_user_id: int | None = None
    status: DefectStatus | None = None
    comment: str = Field(default="", max_length=1000)


class DefectBatchDeleteRequest(BaseModel):
    defect_ids: list[int] = Field(..., min_length=1, max_length=200)
    reason: str = Field(default="", max_length=255)


class DefectAttachmentVisibilityUpdate(BaseModel):
    is_internal: bool


class DefectAttachmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    defect_id: int
    artifact_id: int
    file_name: str
    content_type: str
    size_bytes: int
    is_screenshot: bool
    is_internal: bool
    uploaded_by: int | None = None
    created_at: datetime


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
    root_cause: str = ""
    api_evidence: dict[str, Any] | None = None
    fix_record: str
    assignee_user_id: int | None = None
    reporter_user_id: int | None = None
    linked_case_id: int | None = None
    linked_plan_id: int | None = None
    linked_run_id: int | None = None
    linked_result_id: int | None = None
    allowed_next_statuses: list[str] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class DefectCommentCreate(BaseModel):
    content: str = Field(..., min_length=1, max_length=4000)


class DefectCommentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    defect_id: int
    author_user_id: int | None = None
    author_name: str
    content: str
    is_system_event: bool
    event_type: str
    field_changes: dict[str, Any] | None = None
    created_at: datetime


class DefectImportRowError(BaseModel):
    row_number: int
    reason: str


class DefectImportResult(BaseModel):
    total_rows: int
    created_count: int
    failed_count: int
    created_keys: list[str]
    errors: list[DefectImportRowError]


class DefectTrendPoint(BaseModel):
    date: str
    created_count: int
    resolved_count: int
    closed_count: int


class DefectAnalyticsOut(BaseModel):
    total_count: int
    open_count: int
    resolved_count: int
    closed_count: int
    by_status: dict[str, int]
    by_severity: dict[str, int]
    by_priority: dict[str, int]
    by_category: dict[str, int]
    by_assignee: list[dict[str, Any]]
    trend: list[DefectTrendPoint]


class DefectShareAttachmentSummaryOut(BaseModel):
    total_count: int = 0
    image_count: int = 0
    public_count: int = 0
    public_image_count: int = 0
    internal_count: int = 0
    internal_image_count: int = 0


class DefectShareCreate(BaseModel):
    title: str = Field(..., min_length=2, max_length=200)
    defect_ids: list[int] = Field(..., min_length=1, max_length=100)
    expires_hours: int = Field(default=72, ge=1, le=720)
    require_review_before_writeback: bool = True
    include_attachments: bool = True
    publish_internal_attachments: bool = False
    allowed_fields: list[str] | None = None
    feishu_channel_id: int | None = None
    feishu_webhook_url: str | None = None


class DefectShareBatchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    title: str
    share_token: str
    require_review_before_writeback: bool
    include_attachments: bool = False
    allowed_fields: list[str]
    feishu_channel_id: int | None = None
    expires_at: datetime
    revoked_at: datetime | None = None
    feishu_webhook_notified: bool
    access_count: int
    last_accessed_at: datetime | None = None
    created_at: datetime


class DefectShareAccessLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    batch_id: int
    action: str
    defect_id: int | None = None
    actor_name: str
    client_ip: str
    user_agent: str
    detail_json: dict[str, Any] | None = None
    created_at: datetime


class DefectShareItemOut(BaseModel):
    """分享批次内单条缺陷回写提案明细（供内部审核人获取 share_item_id 与审核状态）。"""

    share_item_id: int
    batch_id: int
    defect_id: int
    defect_key: str
    title: str
    severity: str
    priority: str
    current_status: str
    proposed_status: str | None = None
    proposed_fix_note: str = ""
    submitted_by_name: str = ""
    submitted_source: str = ""
    submitted_at: datetime | None = None
    writeback_status: str = "none"
    reviewed_by: int | None = None
    reviewed_at: datetime | None = None


class PublicDefectAttachmentOut(BaseModel):
    """匿名分享页仅暴露被显式标记为可公开分享（is_internal=False）的附件元数据。"""

    id: int
    file_name: str
    content_type: str
    size_bytes: int
    is_screenshot: bool


class PublicSharedDefectItem(BaseModel):
    """匿名分享页仅暴露授权缺陷的最小可见非敏感字段，严禁包含凭据、敏感环境与内部附件。"""

    share_item_id: int
    defect_id: int
    defect_key: str
    title: str
    module_name: str = ""
    category: str = ""
    severity: str
    priority: str
    status: str
    reproduction_steps: str = ""
    actual_result: str = ""
    expected_result: str = ""
    root_cause: str = ""
    attachments: list[PublicDefectAttachmentOut] = Field(default_factory=list)
    proposed_status: str | None = None
    proposed_fix_note: str = ""
    submitted_by_name: str = ""
    submitted_at: datetime | None = None
    writeback_status: str = "none"


class PublicShareBatchView(BaseModel):
    project_name: str = ""
    title: str
    expires_at: datetime
    require_review_before_writeback: bool
    include_attachments: bool = False
    allowed_external_statuses: list[str]
    items: list[PublicSharedDefectItem]


class PublicShareFeedbackRequest(BaseModel):
    """外部开发人员仅允许提交明确授权的“已解决”或“待复测”状态。"""

    proposed_status: ExternalAllowedStatus = "已解决"
    fix_note: str = Field(..., min_length=1, max_length=2000)
    operator_name: str = Field(..., min_length=1, max_length=120)
    source: str = Field(default="feishu_share_page", max_length=64)


class ShareReviewDecision(BaseModel):
    approve: bool = True
    comment: str = Field(default="", max_length=1000)
