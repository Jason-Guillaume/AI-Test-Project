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

DEFAULT_STORAGE_DIR = Path(os.getenv("ARTIFACT_STORAGE_DIR") or os.getenv("STORAGE_ROOT") or "./data/artifacts").resolve()
ALLURE_DEDICATED_PREFIX = "allure_reports/"


@dataclass(frozen=True)
class ArtifactAccessDescriptor:
    """产物受控读取描述符。"""

    storage_path: str
    absolute_path: Path
    size_bytes: int
    sha256: str


def get_storage_root() -> Path:
    """获取并确保受控产物存储根目录存在（兼容 ARTIFACT_STORAGE_DIR 与 STORAGE_ROOT）。"""
    configured = os.getenv("ARTIFACT_STORAGE_DIR") or os.getenv("STORAGE_ROOT") or str(DEFAULT_STORAGE_DIR)
    root = Path(configured).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def get_allure_reports_root() -> Path:
    """获取独立只读卸载专用的 Allure 静态报告根目录（严禁与其他产物混放）。"""
    configured = (os.getenv("ALLURE_REPORT_ROOT") or "").strip()
    root = Path(configured).resolve() if configured else (get_storage_root() / "allure_reports").resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def resolve_allure_bundle_dir(extracted_rel_dir: str) -> tuple[Path, bool]:
    """解析 Allure 静态报告解压目录，返回 (规范绝对路径, 是否位于独立报告根目录可安全卸载)。"""
    normalized = (extracted_rel_dir or "").strip().replace("\\", "/")
    if not normalized or "\x00" in normalized or Path(normalized).is_absolute() or ".." in Path(normalized).parts:
        raise ValueError("非法 Allure 报告目录路径")
    if normalized.startswith(ALLURE_DEDICATED_PREFIX):
        sub_rel = normalized[len(ALLURE_DEDICATED_PREFIX) :].lstrip("/")
        if not sub_rel or ".." in Path(sub_rel).parts:
            raise ValueError("非法 Allure 报告子路径")
        report_root = get_allure_reports_root()
        return _ensure_within_root(report_root, report_root / sub_rel), True
    storage_root = get_storage_root()
    return _ensure_within_root(storage_root, storage_root / normalized), False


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
