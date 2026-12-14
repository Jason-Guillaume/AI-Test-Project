"""结构化草稿产物字段级 Diff、条目级 Diff、代码统一 Diff 与选择性合并辅助函数。"""
from __future__ import annotations

import copy
import difflib
from typing import Any


def extract_items_list(content: dict[str, Any]) -> tuple[str | None, list[dict[str, Any]]]:
    """提取结构化产物中的条目列表（items/cases/test_points/rules/requirements）。"""
    for key in ("items", "cases", "test_points", "rules", "requirements"):
        val = content.get(key)
        if isinstance(val, list):
            return key, [it for it in val if isinstance(it, dict)]
    return None, [content] if content else []


def item_identity(item: dict[str, Any], idx: int) -> str:
    """获取单条草稿条目的稳定标识（供选择性采纳与幂等入库键使用）。"""
    for k in ("item_id", "id", "key", "code"):
        if item.get(k) is not None:
            return str(item[k])
    return f"idx_{idx}"


def compute_structured_diff(old_content: dict[str, Any], new_content: dict[str, Any]) -> dict[str, Any]:
    """计算字段级、条目级与代码/文本 unified diff。"""
    field_diffs = [
        {"field": k, "old": old_content.get(k), "new": new_content.get(k)}
        for k in sorted(set(old_content.keys()) | set(new_content.keys()))
        if old_content.get(k) != new_content.get(k)
    ]

    list_key_a, list_a = extract_items_list(old_content)
    list_key_b, list_b = extract_items_list(new_content)
    item_diffs: list[dict[str, Any]] = []
    if list_key_a or list_key_b:
        map_a = {item_identity(it, i): it for i, it in enumerate(list_a)}
        map_b = {item_identity(it, i): it for i, it in enumerate(list_b)}
        for k in dict.fromkeys([*map_a.keys(), *map_b.keys()]):
            if k not in map_a:
                item_diffs.append({"item_id": k, "action": "added", "new": map_b[k]})
            elif k not in map_b:
                item_diffs.append({"item_id": k, "action": "removed", "old": map_a[k]})
            elif map_a[k] != map_b[k]:
                changed = [fk for fk in sorted(set(map_a[k]) | set(map_b[k])) if map_a[k].get(fk) != map_b[k].get(fk)]
                item_diffs.append({"item_id": k, "action": "modified", "changed_fields": changed, "old": map_a[k], "new": map_b[k]})

    unified_diffs: dict[str, str] = {}
    for text_field in ("code", "content", "markdown", "definition_yaml"):
        old_txt = old_content.get(text_field)
        new_txt = new_content.get(text_field)
        if isinstance(old_txt, str) or isinstance(new_txt, str):
            diff_lines = list(
                difflib.unified_diff(
                    str(old_txt or "").splitlines(),
                    str(new_txt or "").splitlines(),
                    fromfile=f"{text_field}@old",
                    tofile=f"{text_field}@new",
                    lineterm="",
                )
            )
            if diff_lines:
                unified_diffs[text_field] = "\n".join(diff_lines)

    return {
        "changed_field_count": len(field_diffs),
        "field_diffs": field_diffs,
        "item_diffs": item_diffs,
        "unified_diffs": unified_diffs,
    }


def merge_selective_content(
    cur_content: dict[str, Any],
    src_content: dict[str, Any],
    *,
    accepted_item_ids: list[str] | None,
    rejected_item_ids: list[str] | None,
    accepted_fields: list[str] | None,
) -> dict[str, Any]:
    """按选定的条目/字段将来源修订内容选择性合并到当前内容中（保留未选定的人工修改）。"""
    merged = copy.deepcopy(cur_content)
    for field in (accepted_fields or []):
        if field in src_content:
            merged[field] = copy.deepcopy(src_content[field])

    if accepted_item_ids is not None or rejected_item_ids is not None:
        list_key, cur_items = extract_items_list(merged)
        src_key, src_items = extract_items_list(src_content)
        target_key = list_key or src_key
        if target_key:
            cur_map = {item_identity(it, i): it for i, it in enumerate(cur_items)}
            src_map = {item_identity(it, i): it for i, it in enumerate(src_items)}
            reject_set = set(rejected_item_ids or [])
            for item_id in (accepted_item_ids or []):
                if item_id in src_map and item_id not in reject_set:
                    cur_map[item_id] = copy.deepcopy(src_map[item_id])
            merged[target_key] = list(cur_map.values())
    return merged
