"""代码优先结果解析：从 JUnit XML 与 Allure 2 结果（*-result.json）提取稳定测试身份、参数身份、重试尝试与显式用例编号标签。

身份规则（详见 docs/v2/business-workflow-closure/product-model.md）：
- Allure：canonical_key = fullName（缺失时用 name）；parameter_key = 排除 excluded 后按名称排序的 name=value；
  同一身份的多份结果视为重试尝试，按 start 时间排序，最后一次为最终结论；uuid 只作为尝试标识，不作为测试身份。
- JUnit：canonical_key = classname::name 去掉 pytest 参数后缀；参数后缀 [..] 作为 parameter_key；同身份重复出现视为重试。
- 标签 case_key（allure.label("case_key", "TC-ORDER-001")）是唯一的显式业务映射来源，绝不按名称自动绑定。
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

PARSER_VERSION = "workflow-closure-1"
MAX_ARCHIVE_MEMBERS = 20000
MAX_MEMBER_BYTES = 5 * 1024 * 1024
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
        for p in params or [] if not p.get("excluded")
    )
    return "|".join(f"{k}={v}" for k, v in pairs)[:255]


def attempt_from_allure(data: dict[str, Any], fallback: str) -> ParsedAttempt:
    labels = _labels(data.get("labels") or [])
    canonical = str(data.get("fullName") or data.get("name") or fallback)[:500]
    details = data.get("statusDetails") or {}
    start, stop = int(data.get("start") or 0), int(data.get("stop") or 0)
    framework = (labels.get("framework") or ["pytest"])[0]
    return ParsedAttempt(
        canonical_key=canonical, parameter_key=_parameter_key(data.get("parameters") or []),
        display_name=str(data.get("name") or canonical)[:500], framework=framework[:32],
        status=_ALLURE_STATUS.get(str(data.get("status") or "unknown").lower(), "error"),
        duration_ms=max(0, stop - start), error_message=str(details.get("message") or details.get("trace") or "")[:2000],
        source_path=(labels.get("package") or [""])[0][:500], order_key=start, attempt_ref=str(data.get("uuid") or fallback),
        labels=labels, case_keys=[k.strip() for k in labels.get("case_key", []) if k.strip()],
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
            out.append(attempt_from_allure(data, m.filename))
    return out


def attempt_from_junit(
    *, classname: str, name: str, status: str, duration_ms: int, message: str, file: str, order: int, case_keys: list[str]
) -> ParsedAttempt:
    match = _PARAM_SUFFIX.match(name)
    base, param = (match.group("base"), match.group("param")) if match else (name, "")
    canonical = f"{classname}::{base}" if classname else base
    return ParsedAttempt(
        canonical_key=canonical[:500], parameter_key=param[:255], display_name=name[:500], framework="junit",
        status=status, duration_ms=duration_ms, error_message=message[:2000], source_path=file[:500],
        order_key=order, attempt_ref=f"junit#{order}", case_keys=case_keys,
    )


def parse_junit_bytes(payload: bytes) -> list[ParsedAttempt]:
    """使用 defusedxml 安全解析 JUnit XML；按文档顺序作为尝试顺序。"""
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
        keys = [p.attrib.get("value", "").strip() for p in tc.iter("property") if p.attrib.get("name") == "case_key"]
        out.append(attempt_from_junit(
            classname=tc.attrib.get("classname", ""), name=tc.attrib.get("name", "unnamed"), status=status,
            duration_ms=int(float(tc.attrib.get("time", "0") or 0) * 1000), message=message,
            file=tc.attrib.get("file", ""), order=order, case_keys=[k for k in keys if k],
        ))
    return out


def parse_result_upload(filename: str, payload: bytes) -> list[ParsedAttempt]:
    name = filename.lower()
    if name.endswith(".zip"):
        return parse_allure_archive(payload)
    if name.endswith(".xml"):
        return parse_junit_bytes(payload)
    raise AppError(422, "AUTOMATION_RESULT_FORMAT", "仅支持 JUnit XML（.xml）或 allure-results 打包（.zip）")


def group_attempts(attempts: list[ParsedAttempt]) -> dict[tuple[str, str], list[ParsedAttempt]]:
    """按稳定身份分组并按时间排序；同一 uuid 的重复文件只保留一次，避免 JUnit/Allure 或重复打包双计。"""
    grouped: dict[tuple[str, str], list[ParsedAttempt]] = {}
    seen: set[str] = set()
    for a in attempts:
        if a.attempt_ref in seen:
            continue
        seen.add(a.attempt_ref)
        grouped.setdefault((a.canonical_key, a.parameter_key), []).append(a)
    for items in grouped.values():
        items.sort(key=lambda x: x.order_key)
    return grouped
