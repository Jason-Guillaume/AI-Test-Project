"""Token 预算感知的按需 Skill 加载器与裁剪诊断模块。

核心不变量：
- 严禁以固定字符数（如 [:3000]）静默截断 Skill 正文；
- 按 Token 预算精确裁剪并输出 version、resource_manifest、token_cost、budget_remaining 与显式裁剪诊断事件；
- 绝不自动执行 Skill 附带脚本，所有资源清单强制标注 executable=False。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from app.modules.agents.context_manager import estimate_tokens_marked
from app.modules.agents.models import AgentSkill

DEFAULT_SKILL_TOKEN_BUDGET = 2400
MIN_SKILL_ALLOCATION_TOKENS = 64
_TRUNCATION_MARKER = "\n\n...[已按 Token 预算裁剪，可通过 load_skill_content 按需读取指定参考文档]"


def sanitize_skill_resources(raw: dict[str, Any] | None) -> dict[str, Any]:
    """标准化 Skill 资源结构，强制关闭一切脚本执行权限。"""
    data = dict(raw or {})
    files: list[dict[str, Any]] = []
    for item in data.get("files") or []:
        if isinstance(item, dict) and item.get("path"):
            files.append({
                "path": str(item["path"]),
                "size_bytes": int(item.get("size_bytes") or 0),
                "is_script": bool(item.get("is_script")),
                "executable": False,
            })
    references = {
        str(k): str(v)
        for k, v in (data.get("references") or {}).items()
        if isinstance(k, str)
    }
    return {"references": references, "files": files, "scripts_executable": False}


def build_resource_manifest(resources: dict[str, Any] | None) -> list[dict[str, Any]]:
    """构建只读资源清单（强制 executable=False，显式区分参考文档与不可执行脚本）。"""
    safe = sanitize_skill_resources(resources)
    manifest: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in safe["files"]:
        path = entry["path"]
        seen.add(path)
        manifest.append({
            "path": path,
            "kind": "script" if entry["is_script"] else "reference",
            "size_bytes": entry["size_bytes"],
            "readable": (not entry["is_script"]) and (path in safe["references"]),
            "executable": False,
        })
    for ref_path, ref_text in sorted(safe["references"].items()):
        if ref_path not in seen:
            manifest.append({
                "path": ref_path,
                "kind": "reference",
                "size_bytes": len(ref_text.encode("utf-8")),
                "readable": True,
                "executable": False,
            })
    return manifest


def _trim_text_to_token_limit(text: str, max_tokens: int) -> str:
    """二分查找满足 Token 上限的最长前缀，优先在换行处断开以保留 Markdown 结构。"""
    if max_tokens <= 0 or not text:
        return ""
    if estimate_tokens_marked(text) <= max_tokens:
        return text

    lo, hi = 0, len(text)
    best = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        if estimate_tokens_marked(text[:mid]) <= max_tokens:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    candidate = text[:best]
    nl = candidate.rfind("\n")
    if nl > max(32, len(candidate) // 2):
        candidate = candidate[:nl]
    return candidate.rstrip()


def truncate_markdown_by_tokens(content: str, max_tokens: int) -> tuple[str, int, int, bool]:
    """按 Token 预算裁剪 Markdown 正文，返回 (结果文本, 请求Token, 实际Token, 是否发生裁剪)。"""
    text = str(content or "")
    requested_tokens = estimate_tokens_marked(text)
    budget = max(0, int(max_tokens))
    if requested_tokens <= budget:
        return text, requested_tokens, requested_tokens, False
    if budget <= 0:
        return "", requested_tokens, 0, True

    marker_tokens = estimate_tokens_marked(_TRUNCATION_MARKER)
    if budget <= marker_tokens + 8:
        trimmed = _trim_text_to_token_limit(text, budget)
        return trimmed, requested_tokens, estimate_tokens_marked(trimmed), True

    body = _trim_text_to_token_limit(text, budget - marker_tokens)
    combined = f"{body}{_TRUNCATION_MARKER}" if body else _trim_text_to_token_limit(text, budget)
    return combined, requested_tokens, estimate_tokens_marked(combined), True


def _emit_skill_events(
    on_event: Callable[[str, dict[str, Any]], None] | None,
    events: list[tuple[str, dict[str, Any]]],
) -> None:
    if on_event is None:
        return
    for event_type, payload in events:
        on_event(event_type, payload)


def _resolve_skill_raw_text(
    skill: AgentSkill, resources: dict[str, Any], manifest: list[dict[str, Any]], resource_path: str | None
) -> tuple[str | None, dict[str, Any] | None]:
    """解析待加载的 Skill 正文或只读参考文档；脚本文件一律拒绝自动加载。"""
    if not resource_path:
        return skill.markdown_content or "", None
    script_paths = {item["path"] for item in manifest if item["kind"] == "script"}
    if resource_path in script_paths or resource_path.startswith("scripts/"):
        return None, {
            "error": f"Skill {skill.slug} 的脚本文件不允许自动加载或执行：{resource_path}",
            "slug": skill.slug, "version": skill.version, "scripts_executable": False,
        }
    raw_content = resources["references"].get(resource_path)
    if raw_content is None:
        return None, {
            "error": f"Skill {skill.slug} 中未找到可读参考文档：{resource_path}",
            "slug": skill.slug, "version": skill.version,
            "available_references": sorted(resources["references"].keys()), "scripts_executable": False,
        }
    return raw_content, None


def load_skill_with_budget(
    skill: AgentSkill,
    *,
    token_budget: int = DEFAULT_SKILL_TOKEN_BUDGET,
    resource_path: str | None = None,
    source: str = "on_demand",
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any], list[tuple[str, dict[str, Any]]]]:
    """按显式 Token 预算加载单个 Skill 正文或指定参考文档，返回内容与诊断事件。"""
    resources = sanitize_skill_resources(skill.resources_json)
    manifest = build_resource_manifest(resources)
    raw_content, err_doc = _resolve_skill_raw_text(skill, resources, manifest, resource_path)
    if err_doc is not None:
        return err_doc, []

    budget = max(0, int(token_budget))
    content, req_tokens, token_cost, truncated = truncate_markdown_by_tokens(raw_content or "", budget)
    budget_remaining = max(0, budget - token_cost)
    extra = {"resource_path": resource_path} if resource_path else {}
    events: list[tuple[str, dict[str, Any]]] = [
        ("skill.loaded", {
            "slug": skill.slug, "version": skill.version, "token_cost": token_cost,
            "budget_remaining": budget_remaining, "source": source,
            "resources_count": len(manifest), "truncated": truncated, **extra,
        })
    ]
    if truncated:
        events.append(("skill.budget.trimmed", {
            "slug": skill.slug, "version": skill.version,
            "requested_tokens": req_tokens, "allocated_tokens": token_cost, "truncated": True, **extra,
        }))
    _emit_skill_events(on_event, events)

    doc: dict[str, Any] = {
        "slug": skill.slug, "name": skill.name, "version": skill.version, "description": skill.description,
        "content": content, "available_references": sorted(resources["references"].keys()),
        "resource_manifest": manifest, "resources_count": len(manifest),
        "token_cost": token_cost, "requested_tokens": req_tokens, "allocated_tokens": token_cost,
        "budget_remaining": budget_remaining, "truncated": truncated,
        "source": source, "scripts_executable": False,
    }
    if resource_path:
        doc["resource_path"] = resource_path
    else:
        doc["markdown_content"] = content
    return doc, events


def load_skills_within_budget(
    skills: list[AgentSkill],
    *,
    total_token_budget: int = DEFAULT_SKILL_TOKEN_BUDGET,
    source: str = "pinned",
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
) -> tuple[list[dict[str, Any]], list[tuple[str, dict[str, Any]]], dict[str, Any]]:
    """按统一 Token 总预算顺序加载授权 Skill 列表，预算耗尽时显式记录裁剪诊断，绝不静默丢弃。"""
    ordered = sorted(skills, key=lambda s: s.slug)
    budget_total = max(0, int(total_token_budget))
    remaining = budget_total
    loaded_docs: list[dict[str, Any]] = []
    all_events: list[tuple[str, dict[str, Any]]] = []
    trimmed_slugs: list[str] = []
    skipped_slugs: list[str] = []

    index_event = (
        "skill.index.loaded",
        {"available_count": len(ordered), "slugs": [sk.slug for sk in ordered]},
    )
    all_events.append(index_event)
    _emit_skill_events(on_event, [index_event])

    for idx, skill in enumerate(ordered):
        left_count = len(ordered) - idx
        if remaining < MIN_SKILL_ALLOCATION_TOKENS:
            req_tokens = estimate_tokens_marked(skill.markdown_content or "")
            trim_ev = (
                "skill.budget.trimmed",
                {
                    "slug": skill.slug,
                    "version": skill.version,
                    "requested_tokens": req_tokens,
                    "allocated_tokens": 0,
                    "truncated": True,
                    "reason": "token_budget_exhausted",
                },
            )
            all_events.append(trim_ev)
            _emit_skill_events(on_event, [trim_ev])
            skipped_slugs.append(skill.slug)
            trimmed_slugs.append(skill.slug)
            continue

        # 尽量让每个 Skill 都有机会获得合理配额，同时允许单 Skill 复用未用完的剩余预算
        fair_share = max(MIN_SKILL_ALLOCATION_TOKENS, remaining // left_count)
        req_tokens = estimate_tokens_marked(skill.markdown_content or "")
        alloc_budget = remaining if req_tokens <= remaining and left_count == 1 else min(remaining, max(fair_share, min(req_tokens, remaining)))
        doc, events = load_skill_with_budget(skill, token_budget=alloc_budget, source=source, on_event=None)
        remaining = max(0, remaining - int(doc["token_cost"]))
        doc["budget_remaining"] = remaining
        for ev_name, ev_payload in events:
            if ev_name == "skill.loaded":
                ev_payload["budget_remaining"] = remaining
        _emit_skill_events(on_event, events)
        loaded_docs.append(doc)
        all_events.extend(events)
        if doc["truncated"]:
            trimmed_slugs.append(skill.slug)

    summary = {
        "total_budget": budget_total,
        "tokens_used": budget_total - remaining,
        "budget_remaining": remaining,
        "available_count": len(ordered),
        "loaded_slugs": [d["slug"] for d in loaded_docs],
        "trimmed_slugs": trimmed_slugs,
        "skipped_slugs": skipped_slugs,
    }
    return loaded_docs, all_events, summary
