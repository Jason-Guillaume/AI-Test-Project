"""代码优先结果解析：从 JUnit XML 与 Allure 2 结果（*-result.json）提取稳定测试身份、参数身份、重试尝试与显式用例编号标签。

身份与排序规则：
- Allure：canonical_key = fullName（缺失时用 name）；parameter_key = 排除 excluded 后按名称排序的 name=value；
  同一身份的多份结果按 start 时间排序，最后一次为最终结论；uuid 仅在同来源作用域内用于去重尝试，不作为资产身份。
- JUnit：canonical_key = classname::name 去掉 pytest 参数后缀；参数后缀 [..] 作为 parameter_key；按文档顺序排序。
- 不同分片（shard_id）或不同浏览器/运行配置下的同名测试保持独立身份，绝不误并作重试。
"""
from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from typing import Any

import defusedxml.ElementTree as ET

from app.core.errors import AppError

PARSER_VERSION = "execution-integrity-2"
MAX_ARCHIVE_MEMBERS = 20000
MAX_MEMBER_BYTES = 5 * 1024 * 1024
MAX_JUNIT_BYTES = 50 * 1024 * 1024
_ALLURE_STATUS = {"passed": "passed", "failed": "failed", "broken": "error", "skipped": "skipped", "unknown": "error"}
_PARAM_SUFFIX = re.compile(r"^(?P<base>.*?)\[(?P<param>.*)\]$")


@dataclass(slots=True)
class ParsedAttempt:
    canonical_key: str
    parameter_key: str
    display_name: str
    framework: str
    status: str
    duration_ms: int
    error_message: str = ""
    source_path: str = ""
    order_key: int = 0
    attempt_ref: str = ""
    labels: dict[str, list[str]] = field(default_factory=dict)
    case_keys: list[str] = field(default_factory=list)
    source_format: str = "allure"  # allure / junit / reconciled
    step_key: str = ""
    shard_id: str = ""
    source_file: str = ""
    history_id: str = ""
    raw_parameters: list[dict[str, Any]] = field(default_factory=list)
    reconciliation_conflict: bool = False
    reconciliation_note: str = ""


def _labels(raw: list[dict[str, Any]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for item in raw or []:
        name, value = str(item.get("name") or ""), str(item.get("value") or "")
        if name and value:
            out.setdefault(name, []).append(value)
    return out


def _parameter_key(params: list[dict[str, Any]]) -> str:
    pairs = sorted(
        (str(p.get("name") or ""), str(p.get("value") or ""))
        for p in params or []
        if not p.get("excluded")
    )
    return "|".join(f"{k}={v}" for k, v in pairs)[:255]


def attempt_from_allure(
    data: dict[str, Any],
    fallback: str,
    *,
    step_key: str = "",
    shard_id: str = "",
    source_file: str = "",
) -> ParsedAttempt:
    labels = _labels(data.get("labels") or [])
    canonical = str(data.get("fullName") or data.get("name") or fallback)[:500]
    details = data.get("statusDetails") or {}
    start, stop = int(data.get("start") or 0), int(data.get("stop") or 0)
    framework = (labels.get("framework") or ["pytest"])[0]
    raw_params = [p for p in (data.get("parameters") or []) if isinstance(p, dict)]
    eff_shard = shard_id or (labels.get("shard") or [""])[0]
    return ParsedAttempt(
        canonical_key=canonical,
        parameter_key=_parameter_key(raw_params),
        display_name=str(data.get("name") or canonical)[:500],
        framework=framework[:32],
        status=_ALLURE_STATUS.get(str(data.get("status") or "unknown").lower(), "error"),
        duration_ms=max(0, stop - start),
        error_message=str(details.get("message") or details.get("trace") or "")[:2000],
        source_path=(labels.get("package") or [""])[0][:500],
        order_key=start,
        attempt_ref=str(data.get("uuid") or fallback),
        labels=labels,
        case_keys=[k.strip() for k in labels.get("case_key", []) if k.strip()],
        source_format="allure",
        step_key=step_key,
        shard_id=eff_shard,
        source_file=source_file or fallback,
        history_id=str(data.get("historyId") or ""),
        raw_parameters=raw_params,
    )


def parse_allure_archive(payload: bytes) -> list[ParsedAttempt]:
    """解析 allure-results 目录打包的 zip（仅读取 *-result.json，拒绝超大成员）。"""
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile as exc:
        raise AppError(422, "AUTOMATION_RESULT_INVALID", "无法读取 Allure 结果压缩包") from exc
    members = [m for m in archive.infolist() if m.filename.endswith("-result.json") and not m.is_dir()]
    if len(members) > MAX_ARCHIVE_MEMBERS:
        raise AppError(422, "AUTOMATION_RESULT_TOO_LARGE", f"结果文件数超过 {MAX_ARCHIVE_MEMBERS}")
    out: list[ParsedAttempt] = []
    for m in members:
        if m.file_size > MAX_MEMBER_BYTES:
            continue
        try:
            data = json.loads(archive.read(m).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(data, dict):
            out.append(attempt_from_allure(data, m.filename, source_file=m.filename))
    return out


def attempt_from_junit(
    *,
    classname: str,
    name: str,
    status: str,
    duration_ms: int,
    message: str,
    file: str,
    order: int,
    case_keys: list[str],
    step_key: str = "",
    shard_id: str = "",
    source_file: str = "",
    properties: dict[str, list[str]] | None = None,
) -> ParsedAttempt:
    match = _PARAM_SUFFIX.match(name)
    base, param = (match.group("base"), match.group("param")) if match else (name, "")
    canonical = f"{classname}::{base}" if classname else base
    props = dict(properties or {})
    history_id = (props.get("historyId") or props.get("history_id") or [""])[0]
    eff_shard = shard_id or (props.get("shard") or [""])[0]
    return ParsedAttempt(
        canonical_key=canonical[:500],
        parameter_key=param[:255],
        display_name=name[:500],
        framework="junit",
        status=status,
        duration_ms=duration_ms,
        error_message=message[:2000],
        source_path=file[:500],
        order_key=order,
        attempt_ref=f"junit:{step_key}:{eff_shard}:{source_file}#{order}",
        labels=props,
        case_keys=case_keys,
        source_format="junit",
        step_key=step_key,
        shard_id=eff_shard,
        source_file=source_file,
        history_id=history_id,
    )


def parse_junit_bytes(
    payload: bytes, *, step_key: str = "", shard_id: str = "", source_file: str = ""
) -> list[ParsedAttempt]:
    """使用 defusedxml 安全解析 JUnit XML；按文档顺序作为尝试顺序。"""
    if len(payload) > MAX_JUNIT_BYTES:
        raise AppError(422, "AUTOMATION_RESULT_TOO_LARGE", "JUnit XML 超过 50MB 限制")
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise AppError(422, "AUTOMATION_RESULT_INVALID", "JUnit XML 解析失败") from exc
    out: list[ParsedAttempt] = []
    for order, tc in enumerate(root.iter("testcase")):
        status, message = "passed", ""
        for tag, mapped in (("failure", "failed"), ("error", "error"), ("skipped", "skipped")):
            node = tc.find(tag)
            if node is not None:
                status, message = mapped, node.attrib.get("message", "") or (node.text or "").strip()
                break
        props: dict[str, list[str]] = {}
        for p in tc.iter("property"):
            pname, pval = p.attrib.get("name", "").strip(), p.attrib.get("value", "").strip()
            if pname and pval:
                props.setdefault(pname, []).append(pval)
        out.append(
            attempt_from_junit(
                classname=tc.attrib.get("classname", ""),
                name=tc.attrib.get("name", "unnamed"),
                status=status,
                duration_ms=int(float(tc.attrib.get("time", "0") or 0) * 1000),
                message=message,
                file=tc.attrib.get("file", ""),
                order=order,
                case_keys=props.get("case_key", []),
                step_key=step_key,
                shard_id=shard_id,
                source_file=source_file,
                properties=props,
            )
        )
    return out


def parse_result_upload(filename: str, payload: bytes) -> list[ParsedAttempt]:
    name = filename.lower()
    if name.endswith(".zip"):
        return parse_allure_archive(payload)
    if name.endswith(".xml"):
        return parse_junit_bytes(payload, source_file=filename)
    raise AppError(422, "AUTOMATION_RESULT_FORMAT", "仅支持 JUnit XML（.xml）或 allure-results 打包（.zip）")


def _identity_param_key(a: ParsedAttempt) -> str:
    """区分不同 shard/browser 上下文的逻辑参数键，避免把跨分片或跨浏览器同名用例误判为重试。"""
    extras: list[str] = []
    if a.shard_id:
        extras.append(f"shard={a.shard_id}")
    browser = (a.labels.get("browser") or [""])[0]
    if browser and f"browser={browser}" not in a.parameter_key:
        extras.append(f"browser={browser}")
    if not extras:
        return a.parameter_key
    joined = "|".join([p for p in [a.parameter_key, *extras] if p])
    return joined[:255]


def group_attempts(attempts: list[ParsedAttempt]) -> dict[tuple[str, str], list[ParsedAttempt]]:
    """按稳定身份分组并按框架顺序排序；重复 attempt_ref 仅在同来源作用域内去重。"""
    grouped: dict[tuple[str, str], list[ParsedAttempt]] = {}
    seen: set[tuple[str, str, str, str]] = set()
    for a in attempts:
        dedupe_scope = (a.source_format, a.step_key, a.shard_id, a.attempt_ref)
        if a.attempt_ref and dedupe_scope in seen:
            continue
        seen.add(dedupe_scope)
        key = (a.canonical_key, _identity_param_key(a))
        grouped.setdefault(key, []).append(a)
    for items in grouped.values():
        items.sort(key=lambda x: (x.order_key, x.attempt_ref))
    return grouped
