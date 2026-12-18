"""规范化原文游标分页编解码与 UTF-8 字符边界安全切片辅助。"""
from __future__ import annotations

from app.core.errors import AppError
from app.modules.knowledge.reader.schemas import DocumentContentBlockOut


def encode_content_cursor(version: int, proj_rev: str, block_idx: int, byte_offset: int) -> str:
    """编码绑定文档版本与投影修订的消费游标（使用 | 分隔，兼容含冒号的 proj_rev）。"""
    return f"v{version}|{proj_rev}|{block_idx}|{byte_offset}"


def decode_content_cursor(cursor: str, *, expected_version: int, expected_proj_rev: str) -> tuple[int, int]:
    """解码并校验消费游标；版本或投影修订变更时返回 409。"""
    parts = cursor.split("|")
    if len(parts) != 4 or not parts[0].startswith("v"):
        raise AppError(422, "INVALID_CONTENT_CURSOR", "原文分页游标格式无效")
    try:
        cur_ver = int(parts[0][1:])
        block_idx = int(parts[2])
        byte_offset = int(parts[3])
    except ValueError as exc:
        raise AppError(422, "INVALID_CONTENT_CURSOR", "原文分页游标格式无效") from exc
    if cur_ver != expected_version or (expected_proj_rev and parts[1] != expected_proj_rev):
        raise AppError(409, "CONTENT_CURSOR_STALE", "原文版本或阅读投影已变更，请重新加载")
    if block_idx < 0 or byte_offset < 0:
        raise AppError(422, "INVALID_CONTENT_CURSOR", "原文分页游标偏移非法")
    return block_idx, byte_offset


def slice_utf8_prefix(raw_bytes: bytes, max_bytes: int) -> tuple[str, int]:
    """按 UTF-8 字符边界截取最多 max_bytes 字节，绝不劈裂多字节字符。"""
    if len(raw_bytes) <= max_bytes:
        return raw_bytes.decode("utf-8"), len(raw_bytes)
    end = max_bytes
    while end > 0 and (raw_bytes[end] & 0xC0) == 0x80:
        end -= 1
    if end == 0:
        end = 1
        while end < len(raw_bytes) and (raw_bytes[end] & 0xC0) == 0x80:
            end += 1
    return raw_bytes[:end].decode("utf-8"), end


def consume_content_page(
    flat: list[DocumentContentBlockOut],
    *,
    start_idx: int,
    start_offset: int,
    safe_size: int,
    safe_max: int,
    target_version: int,
    proj_rev: str,
) -> tuple[list[DocumentContentBlockOut], int, bool, str | None]:
    """从指定块索引与 UTF-8 字节偏移消费一页有界原文，返回 (items, used_bytes, truncated, next_cursor)。"""
    cur_idx, cur_offset = start_idx, start_offset
    bounded: list[DocumentContentBlockOut] = []
    used_bytes, truncated_by_bytes = 0, False
    next_cursor: str | None = None

    while cur_idx < len(flat) and len(bounded) < safe_size:
        blk = flat[cur_idx]
        full_bytes = blk.text.encode("utf-8")
        if cur_offset > len(full_bytes):
            raise AppError(422, "INVALID_CONTENT_CURSOR", "原文分页游标超出块长度")
        rem_bytes = full_bytes[cur_offset:]
        rem_len = len(rem_bytes)
        if bounded and (used_bytes + rem_len) > safe_max:
            truncated_by_bytes = True
            next_cursor = encode_content_cursor(target_version, proj_rev, cur_idx, cur_offset)
            break
        if not bounded and rem_len > safe_max:
            cut_text, consumed = slice_utf8_prefix(rem_bytes, safe_max)
            bounded.append(blk.model_copy(update={"text": cut_text}))
            used_bytes, truncated_by_bytes = consumed, True
            next_off = cur_offset + consumed
            if next_off < len(full_bytes):
                next_cursor = encode_content_cursor(target_version, proj_rev, cur_idx, next_off)
            elif cur_idx + 1 < len(flat):
                next_cursor = encode_content_cursor(target_version, proj_rev, cur_idx + 1, 0)
            break
        piece_text = rem_bytes.decode("utf-8") if cur_offset > 0 else blk.text
        bounded.append(blk.model_copy(update={"text": piece_text}) if cur_offset > 0 else blk)
        used_bytes += rem_len
        cur_idx += 1
        cur_offset = 0

    if next_cursor is None and cur_idx < len(flat):
        next_cursor = encode_content_cursor(target_version, proj_rev, cur_idx, cur_offset)
    return bounded, used_bytes, truncated_by_bytes, next_cursor
