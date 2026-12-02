"""自动化脚本工作区受控文件管理、版本历史、差异对比与运行 Pydantic Schema。"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ScriptFileNode(BaseModel):
    """受控工作区文件树节点。"""

    name: str
    path: str
    node_type: Literal["dir", "file"]
    size_bytes: int = 0
    updated_at: datetime | None = None
    children: list[ScriptFileNode] = Field(default_factory=list)


ScriptFileNode.model_rebuild()


class ScriptFileContentOut(BaseModel):
    """受控脚本文件内容与版本哈希响应。"""

    rel_path: str
    content: str
    sha256: str
    size_bytes: int
    latest_revision: int
    updated_at: datetime | None = None


class ScriptFileSaveRequest(BaseModel):
    """脚本文件新建或原子保存请求（支持 SHA-256 乐观锁）。"""

    rel_path: str = Field(..., min_length=1, max_length=500)
    content: str = Field(default="")
    expected_sha256: str | None = Field(default=None, max_length=64)
    change_note: str = Field(default="", max_length=300)


class ScriptFileSaveOut(BaseModel):
    """脚本文件保存结果。"""

    rel_path: str
    sha256: str
    size_bytes: int
    revision_no: int
    created: bool
    updated_at: datetime


class ScriptFileRenameRequest(BaseModel):
    """脚本文件受控重命名或移动请求。"""

    old_path: str = Field(..., min_length=1, max_length=500)
    new_path: str = Field(..., min_length=1, max_length=500)


class ScriptFileRenameOut(BaseModel):
    """脚本文件重命名结果。"""

    old_path: str
    new_path: str
    renamed: bool = True


class ScriptFileDeleteOut(BaseModel):
    """脚本文件删除结果。"""

    rel_path: str
    deleted: bool = True


class ScriptSearchMatchOut(BaseModel):
    """受控全文搜索单条命中项。"""

    rel_path: str
    line_no: int
    line_text: str


class ScriptSearchOut(BaseModel):
    """受控全文搜索响应。"""

    query: str
    total: int
    truncated: bool = False
    matches: list[ScriptSearchMatchOut] = Field(default_factory=list)


class ScriptFileRevisionOut(BaseModel):
    """脚本文件历史版本快照条目。"""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    local_project_id: int
    rel_path: str
    revision_no: int
    content_sha256: str
    author_user_id: int | None = None
    change_note: str
    created_at: datetime


class ScriptFileDiffOut(BaseModel):
    """脚本文件版本差异对比响应（标准 Unified Diff）。"""

    rel_path: str
    from_label: str
    to_label: str
    from_rev: int | None = None
    to_rev: int | None = None
    added_lines: int
    removed_lines: int
    diff_text: str


class ScriptFileRollbackRequest(BaseModel):
    """脚本文件回滚请求。"""

    rel_path: str = Field(..., min_length=1, max_length=500)
    target_rev: int = Field(..., ge=1)
    change_note: str = Field(default="", max_length=300)


class ScriptRunRequest(BaseModel):
    """受控白名单运行单个测试脚本请求。"""

    rel_path: str = Field(..., min_length=1, max_length=500)
    environment_id: int | None = None
    timeout_seconds: int = Field(default=60, ge=1, le=300)


class ScriptRunOut(BaseModel):
    """受控测试脚本单次运行持久化返回结果。"""

    run_id: int
    job_id: int
    report_id: int
    status: str
    exit_code: int
    duration_ms: int
    stdout: str
    stderr: str
    log_artifact_id: int
