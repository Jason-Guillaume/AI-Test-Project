"""受控产物文件存储（截图、Playwright Trace、执行日志、Allure 报告）。

大文件不入 PostgreSQL，仅在数据库 artifacts 表存元数据。
强制校验相对路径与根目录边界，防止路径穿越（Path Traversal）。
"""
from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path

DEFAULT_STORAGE_DIR = Path(os.getenv("ARTIFACT_STORAGE_DIR", "./data/artifacts")).resolve()


def get_storage_root() -> Path:
    root = Path(os.getenv("ARTIFACT_STORAGE_DIR", str(DEFAULT_STORAGE_DIR))).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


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
    target = (root / rel_path).resolve()
    if not str(target).startswith(str(root)):
        raise ValueError("非法产物存储路径")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)

    digest = hashlib.sha256(content).hexdigest()
    return rel_path.as_posix(), len(content), digest


def resolve_artifact_path(storage_path: str) -> Path:
    """将相对存储路径安全解析为绝对路径，拒绝任何目录穿越。"""
    root = get_storage_root()
    target = (root / storage_path).resolve()
    if not str(target).startswith(str(root)):
        raise ValueError("非法产物访问路径（检测到目录穿越）")
    return target
