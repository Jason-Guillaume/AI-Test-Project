"""自动化脚本工作区受控文件系统校验、原子读写与安全遍历工具。"""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.modules.automation.models import LocalProject, ScriptFileRevision
from app.modules.automation.script_schemas import ScriptFileNode
from app.modules.automation.workspace import validate_authorized_path, validate_subpath_within_workspace

MAX_SCRIPT_FILE_BYTES = 1024 * 1024  # 1MB 文本读写上限
MAX_TREE_NODES = 2000
MAX_SEARCH_FILES = 500
SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"})
FORBIDDEN_SECRET_FILENAMES = frozenset({".env", "id_rsa", "id_ed25519", "id_ecdsa", ".npmrc", ".pypirc", ".netrc"})
FORBIDDEN_SECRET_SUFFIXES = frozenset({".pem", ".key", ".p12", ".pfx", ".jks"})
_SECRET_CONTENT_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bsk-(?:live|test|proj)?-?[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{16,}\b"),
)


def load_workspace_root(db: Session, project_id: int, local_project_id: int) -> tuple[LocalProject, Path]:
    """加载授权本地项目并校验其根目录位于平台授权边界内。"""
    lp = db.scalar(
        select(LocalProject).where(LocalProject.id == local_project_id, LocalProject.project_id == project_id)
    )
    if lp is None:
        raise AppError(404, "LOCAL_PROJECT_NOT_FOUND", "本地项目不存在")
    return lp, validate_authorized_path(lp.root_path, must_exist=True)


def validate_script_rel_path(root: Path, rel_path: str, *, allow_root: bool = False) -> tuple[Path, str]:
    """校验脚本相对路径防穿越、防符号链接逃逸，并拦截系统目录与敏感凭据文件。"""
    cleaned = rel_path.strip()
    if not cleaned and not allow_root:
        raise AppError(400, "INVALID_FILE_PATH", "文件路径不能为空")
    target = validate_subpath_within_workspace(root, cleaned)
    if target == root:
        if allow_root:
            return target, ""
        raise AppError(400, "INVALID_FILE_PATH", "文件路径不能指向工作区根目录")
    norm_rel = target.relative_to(root).as_posix()
    parts = Path(norm_rel).parts
    if any(part in SKIP_DIRS for part in parts):
        raise AppError(403, "FORBIDDEN_SYSTEM_PATH", f"禁止访问受保护目录：{norm_rel}")
    fname = target.name.lower()
    if (
        fname in FORBIDDEN_SECRET_FILENAMES
        or fname.startswith(".env.")
        or target.suffix.lower() in FORBIDDEN_SECRET_SUFFIXES
    ):
        raise AppError(403, "SENSITIVE_FILE_BLOCKED", f"禁止读写敏感凭据文件：{norm_rel}")
    return target, norm_rel


def assert_no_secret_content(content: str) -> None:
    """校验待写入文本不包含高危明文私钥或云厂商密钥。"""
    for pat in _SECRET_CONTENT_PATTERNS:
        if pat.search(content):
            raise AppError(
                400,
                "SENSITIVE_SECRET_WRITE_BLOCKED",
                "检测到疑似明文密钥或私钥内容，禁止写入脚本工作区，请改用平台加密凭据或环境变量引用",
            )


def read_text_file_checked(target: Path, norm_rel: str) -> tuple[str, str, int, datetime]:
    """安全读取受控 UTF-8 文本文件（限制 <= 1MB，拒绝二进制文件）。"""
    if not target.exists() or not target.is_file():
        raise AppError(404, "SCRIPT_FILE_NOT_FOUND", f"文件不存在：{norm_rel}")
    stat = target.stat()
    if stat.st_size > MAX_SCRIPT_FILE_BYTES:
        raise AppError(400, "FILE_TOO_LARGE", f"文件 {norm_rel} 超过 1MB 读取上限")
    raw = target.read_bytes()
    if b"\x00" in raw:
        raise AppError(400, "BINARY_FILE_NOT_SUPPORTED", f"不支持读取二进制文件：{norm_rel}")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise AppError(400, "BINARY_FILE_NOT_SUPPORTED", f"文件不是有效的 UTF-8 文本：{norm_rel}") from exc
    return text, hashlib.sha256(raw).hexdigest(), len(raw), datetime.fromtimestamp(stat.st_mtime, tz=UTC)


def atomic_write_text(target: Path, content: str) -> tuple[str, int, datetime]:
    """通过同目录临时文件 + fsync + os.replace 原子写入文本文件。"""
    raw = content.encode("utf-8")
    if len(raw) > MAX_SCRIPT_FILE_BYTES:
        raise AppError(400, "FILE_TOO_LARGE", "文件内容超过 1MB 写入上限")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=str(target.parent), prefix=".atp_write_", delete=False) as tf:
            tf.write(raw)
            tf.flush()
            os.fsync(tf.fileno())
            tmp_path = tf.name
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.unlink(tmp_path)
    stat = target.stat()
    return hashlib.sha256(raw).hexdigest(), len(raw), datetime.fromtimestamp(stat.st_mtime, tz=UTC)


def next_revision_no(db: Session, local_project_id: int, norm_rel: str) -> int:
    """计算指定脚本文件的下一个递增修订号。"""
    current = db.scalar(
        select(func.max(ScriptFileRevision.revision_no)).where(
            ScriptFileRevision.local_project_id == local_project_id,
            ScriptFileRevision.rel_path == norm_rel,
        )
    )
    return int(current or 0) + 1


def build_tree_nodes(root: Path, directory: Path, counter: list[int]) -> list[ScriptFileNode]:
    """递归构建受控工作区文件树（自动跳过依赖与缓存目录，拦截逃逸符号链接）。"""
    nodes: list[ScriptFileNode] = []
    try:
        entries = sorted(directory.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except OSError:
        return nodes
    for entry in entries:
        if counter[0] >= MAX_TREE_NODES or entry.name in SKIP_DIRS:
            continue
        if entry.is_symlink():
            try:
                entry.resolve().relative_to(root)
            except ValueError:
                continue
        rel = entry.relative_to(root).as_posix()
        try:
            st = entry.stat()
        except OSError:
            continue
        counter[0] += 1
        mtime = datetime.fromtimestamp(st.st_mtime, tz=UTC)
        if entry.is_dir():
            nodes.append(
                ScriptFileNode(
                    name=entry.name,
                    path=rel,
                    node_type="dir",
                    size_bytes=0,
                    updated_at=mtime,
                    children=build_tree_nodes(root, entry, counter),
                )
            )
        elif entry.is_file():
            nodes.append(
                ScriptFileNode(
                    name=entry.name,
                    path=rel,
                    node_type="file",
                    size_bytes=st.st_size,
                    updated_at=mtime,
                )
            )
    return nodes


def iter_safe_text_files(root: Path) -> list[tuple[Path, str]]:
    """枚举受控工作区内可全文检索的非敏感文本文件列表。"""
    files: list[tuple[Path, str]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for fname in sorted(filenames):
            if len(files) >= MAX_SEARCH_FILES:
                return files
            low = fname.lower()
            if low in FORBIDDEN_SECRET_FILENAMES or low.startswith(".env."):
                continue
            fpath = Path(dirpath) / fname
            if fpath.is_symlink() or fpath.suffix.lower() in FORBIDDEN_SECRET_SUFFIXES:
                continue
            try:
                resolved = fpath.resolve()
                rel = resolved.relative_to(root).as_posix()
                if resolved.stat().st_size <= MAX_SCRIPT_FILE_BYTES:
                    files.append((resolved, rel))
            except (OSError, ValueError):
                continue
    return files
