"""受控产物文件存储与访问协议（截图、Playwright Trace、执行日志、报告）。

大文件不入 PostgreSQL，仅在数据库 artifacts 表存元数据与 SHA-256。
使用 Path.is_relative_to 强制校验根目录边界，杜绝路径穿越（Path Traversal）。
"""
from __future__ import annotations

import hashlib
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

DEFAULT_STORAGE_DIR = Path(os.getenv("ARTIFACT_STORAGE_DIR", "./data/artifacts")).resolve()


@dataclass(frozen=True)
class ArtifactAccessDescriptor:
    """产物受控读取描述符。"""

    storage_path: str
    absolute_path: Path
    size_bytes: int
    sha256: str


def get_storage_root() -> Path:
    """获取并确保受控产物存储根目录存在。"""
    root = Path(os.getenv("ARTIFACT_STORAGE_DIR", str(DEFAULT_STORAGE_DIR))).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _ensure_within_root(root: Path, candidate: Path) -> Path:
    """严格校验解析后的路径位于受控根目录内，防止同前缀目录逃逸。"""
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("非法产物访问路径（检测到目录穿越）")
    return resolved


def save_artifact_bytes(
    *,
    project_id: int,
    category: str,
    filename: str,
    content: bytes,
) -> tuple[str, int, str]:
    """将产物安全写入受控目录，返回 (相对存储路径, 字节大小, sha256)。"""
    safe_category = "".join(ch for ch in category if ch.isalnum() or ch in {"_", "-"}) or "misc"
    safe_name = Path(filename).name.replace("..", "_") or "artifact.bin"
    rel_dir = Path(f"project_{project_id}") / safe_category
    unique_name = f"{uuid.uuid4().hex[:12]}_{safe_name}"
    rel_path = rel_dir / unique_name

    root = get_storage_root()
    target = _ensure_within_root(root, root / rel_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)

    digest = hashlib.sha256(content).hexdigest()
    return rel_path.as_posix(), len(content), digest


def resolve_artifact_path(storage_path: str) -> Path:
    """将相对存储路径安全解析为绝对路径，拒绝任何目录穿越。"""
    if not storage_path or Path(storage_path).is_absolute():
        raise ValueError("非法产物访问路径（必须为相对路径）")
    root = get_storage_root()
    return _ensure_within_root(root, root / storage_path)


def read_artifact_bytes(storage_path: str) -> bytes:
    """受控读取产物字节内容。"""
    target = resolve_artifact_path(storage_path)
    if not target.is_file():
        raise FileNotFoundError(f"产物文件不存在：{storage_path}")
    return target.read_bytes()


def delete_artifact_file(storage_path: str) -> bool:
    """受控删除产物文件，不存在时返回 False。"""
    target = resolve_artifact_path(storage_path)
    if target.is_file():
        target.unlink()
        return True
    return False
