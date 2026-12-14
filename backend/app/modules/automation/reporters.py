"""真实测试结果解析（JUnit XML / Allure Results）、真实 Allure CLI 报告生成与日志流服务。

严格禁止字符串拼接伪造 Allure HTML 报告；所有报告均由真实 Allure CLI 生成。
"""
from __future__ import annotations

import asyncio
import codecs
import hashlib
import json
import os
import shutil
import subprocess
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import defusedxml.ElementTree as ET

from app.core.errors import AppError
from app.core.storage import get_storage_root, resolve_artifact_path


@dataclass(slots=True)
class ParsedTestCaseResult:
    case_title: str
    status: str  # passed / failed / skipped / error
    duration_ms: int
    error_message: str = ""
    actual_result: str = ""
    metrics_json: dict[str, Any] | None = None


@dataclass(slots=True)
class AllureReportBundle:
    index_rel_path: str
    report_dir_rel_path: str
    size_bytes: int
    sha256: str
    file_count: int
    allure_version: str


def find_allure_cli() -> str | None:
    """定位可用的真实 Allure CLI 可执行文件。"""
    candidates = [
        os.getenv("ALLURE_CLI_PATH", "").strip(),
        shutil.which("allure") or "",
        str(Path.home() / ".local/opt/allure/node_modules/.bin/allure"),
        "/usr/local/bin/allure",
        "/opt/homebrew/bin/allure",
    ]
    for cand in candidates:
        if cand and Path(cand).exists() and os.access(cand, os.X_OK):
            return cand
    return None


def parse_junit_xml_file(
    xml_path: Path,
    *,
    step_key: str = "",
    shard_id: str = "",
    diagnostics: list[dict[str, Any]] | None = None,
) -> list[ParsedTestCaseResult]:
    """使用 defusedxml 安全解析 JUnit XML（pytest --junitxml 输出），损坏文件记入诊断不伪造结果。"""
    if not xml_path.exists() or not xml_path.is_file():
        if diagnostics is not None:
            diagnostics.append({"kind": "missing_junit", "file": str(xml_path.name), "step_key": step_key, "message": "JUnit 文件不存在"})
        return []
    if xml_path.stat().st_size > 50 * 1024 * 1024:
        if diagnostics is not None:
            diagnostics.append({"kind": "oversized_junit", "file": str(xml_path.name), "step_key": step_key, "message": "JUnit 文件超过 50MB 限制"})
        return []
    try:
        tree = ET.parse(str(xml_path))
    except Exception as exc:  # noqa: BLE001
        if diagnostics is not None:
            diagnostics.append({"kind": "malformed_junit", "file": str(xml_path.name), "step_key": step_key, "message": f"JUnit XML 解析失败：{exc}"})
        return []
    root = tree.getroot()
    cases: list[ParsedTestCaseResult] = []
    suite_name = root.attrib.get("name", "")

    for order, tc in enumerate(root.iter("testcase")):
        classname = tc.attrib.get("classname", "")
        name = tc.attrib.get("name", "unnamed")
        title = f"{classname}::{name}" if classname else name
        duration_ms = int(float(tc.attrib.get("time", "0") or 0) * 1000)

        failure = tc.find("failure")
        error = tc.find("error")
        skipped = tc.find("skipped")
        props: dict[str, list[str]] = {}
        for p in tc.iter("property"):
            pn, pv = p.attrib.get("name", "").strip(), p.attrib.get("value", "").strip()
            if pn and pv:
                props.setdefault(pn, []).append(pv)
        identity = {
            "classname": classname, "name": name, "file": tc.attrib.get("file", ""), "suite": suite_name,
            "order": order, "case_keys": props.get("case_key", []), "properties": props,
            "step_key": step_key, "shard_id": shard_id, "source_file": xml_path.name,
        }
        before = len(cases)

        if failure is not None:
            msg = failure.attrib.get("message", "") or (failure.text or "").strip()
            cases.append(ParsedTestCaseResult(case_title=title, status="failed", duration_ms=duration_ms, error_message=msg[:2000]))
        elif error is not None:
            msg = error.attrib.get("message", "") or (error.text or "").strip()
            cases.append(ParsedTestCaseResult(case_title=title, status="error", duration_ms=duration_ms, error_message=msg[:2000]))
        elif skipped is not None:
            msg = skipped.attrib.get("message", "") or (skipped.text or "").strip()
            cases.append(ParsedTestCaseResult(case_title=title, status="skipped", duration_ms=duration_ms, actual_result=msg[:1000]))
        else:
            cases.append(ParsedTestCaseResult(case_title=title, status="passed", duration_ms=duration_ms))
        if len(cases) > before:
            cases[-1].metrics_json = {"source_format": "junit", "step_key": step_key, "shard_id": shard_id, "junit_identity": identity}
    return cases


def parse_allure_results_dir(
    results_dir: Path,
    *,
    step_key: str = "",
    shard_id: str = "",
    diagnostics: list[dict[str, Any]] | None = None,
) -> list[ParsedTestCaseResult]:
    """解析 Allure Results 目录下的 *-result.json 真实测试结果文件，保留 historyId/labels/parameters 并限流防损坏。"""
    if not results_dir.exists() or not results_dir.is_dir():
        return []
    cases: list[ParsedTestCaseResult] = []
    status_map = {"passed": "passed", "failed": "failed", "broken": "error", "skipped": "skipped", "unknown": "error"}
    files = sorted(results_dir.glob("*-result.json"))[:20000]
    for json_file in files:
        if json_file.stat().st_size > 5 * 1024 * 1024:
            if diagnostics is not None:
                diagnostics.append({"kind": "oversized_allure", "file": json_file.name, "step_key": step_key, "message": "Allure 结果文件超 5MB"})
            continue
        try:
            data = json.loads(json_file.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            if diagnostics is not None:
                diagnostics.append({"kind": "malformed_allure", "file": json_file.name, "step_key": step_key, "message": f"Allure JSON 解析失败：{exc}"})
            continue
        if not isinstance(data, dict):
            continue
        title = str(data.get("fullName") or data.get("name") or json_file.stem)
        raw_status = str(data.get("status") or "unknown").lower()
        mapped_status = status_map.get(raw_status, "error")
        start_ms, stop_ms = int(data.get("start") or 0), int(data.get("stop") or 0)
        details = data.get("statusDetails") or {}
        err_msg = str(details.get("message") or details.get("trace") or "")[:2000]
        cases.append(
            ParsedTestCaseResult(
                case_title=title,
                status=mapped_status,
                duration_ms=max(0, stop_ms - start_ms),
                error_message=err_msg,
                metrics_json={
                    "source_format": "allure",
                    "step_key": step_key,
                    "shard_id": shard_id,
                    "source_file": json_file.name,
                    "allure_uuid": data.get("uuid", ""),
                    "allure_status": raw_status,
                    "allure_identity": {
                        k: data.get(k)
                        for k in ("uuid", "historyId", "fullName", "name", "labels", "parameters", "start", "stop", "status", "statusDetails")
                    },
                },
            )
        )
    return cases


def generate_real_allure_report(
    *,
    results_dir: Path,
    project_id: int,
    run_id: int,
    timeout_seconds: int = 120,
) -> AllureReportBundle:
    """调用真实 Allure CLI 生成静态 HTML 报告目录，严禁伪造 HTML。"""
    if not results_dir.exists() or not results_dir.is_dir():
        raise RuntimeError(f"Allure 结果目录不存在：{results_dir}")
    result_files = list(results_dir.glob("*-result.json"))
    if not result_files:
        raise RuntimeError(f"Allure 结果目录中未找到 *-result.json：{results_dir}")

    allure_bin = find_allure_cli()
    if not allure_bin:
        raise RuntimeError("未检测到已安装的 Allure CLI（请安装 allure 或配置 ALLURE_CLI_PATH）")

    ver_proc = subprocess.run([allure_bin, "--version"], capture_output=True, text=True, timeout=15, check=False)
    allure_version = ver_proc.stdout.strip() or "unknown"

    storage_root = get_storage_root()
    report_rel_dir = Path(f"project_{project_id}") / "allure" / f"run_{run_id}"
    report_abs_dir = (storage_root / report_rel_dir).resolve()
    if not report_abs_dir.is_relative_to(storage_root):
        raise ValueError("非法 Allure 报告输出路径")
    report_abs_dir.parent.mkdir(parents=True, exist_ok=True)

    proc = subprocess.run(
        [allure_bin, "generate", str(results_dir), "-o", str(report_abs_dir), "--clean"],
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Allure CLI 生成报告失败（exit={proc.returncode}）：{proc.stderr.strip() or proc.stdout.strip()}")

    index_file = report_abs_dir / "index.html"
    if not index_file.exists():
        raise RuntimeError("Allure CLI 未生成 index.html")

    index_bytes = index_file.read_bytes()
    file_count = sum(1 for p in report_abs_dir.rglob("*") if p.is_file())
    return AllureReportBundle(
        index_rel_path=(report_rel_dir / "index.html").as_posix(),
        report_dir_rel_path=report_rel_dir.as_posix(),
        size_bytes=len(index_bytes),
        sha256=hashlib.sha256(index_bytes).hexdigest(),
        file_count=file_count,
        allure_version=allure_version,
    )


_MAX_COMBINED_LOG_BYTES = 16 * 1024 * 1024


def write_combined_log_file(
    project_id: int, pipeline_run_id: int, step_log_paths: list[tuple[str, str]],
) -> tuple[str, int, str]:
    """流式分块合并步骤日志至受控存储路径，限制总大小防大日志 OOM。"""
    rel_path = f"project_{project_id}/log/{uuid.uuid4().hex[:12]}_pipeline_run_{pipeline_run_id}.log"
    root = get_storage_root()
    target = (root / rel_path).resolve()
    if not target.is_relative_to(root / f"project_{project_id}" / "log"):
        raise ValueError("非法合并日志路径")
    target.parent.mkdir(parents=True, exist_ok=True)
    hasher, written, truncated = hashlib.sha256(), 0, False
    notice = "\n[合并总日志已达大小限制，完整日志请按步骤查看或下载]\n".encode()
    limit = _MAX_COMBINED_LOG_BYTES - len(notice)

    def _emit(out_fp: Any, data: bytes) -> bool:
        nonlocal written, truncated
        if truncated or not data:
            return not truncated
        if written + len(data) > limit:
            part = data[: max(0, limit - written)] + notice
            out_fp.write(part)
            hasher.update(part)
            written += len(part)
            truncated = True
            return False
        out_fp.write(data)
        hasher.update(data)
        written += len(data)
        return True

    with target.open("wb") as out_fp:
        for sid, rel_p in step_log_paths:
            abs_p = resolve_artifact_path(rel_p)
            if not abs_p.exists() or not _emit(out_fp, f"===== STEP: {sid} =====\n".encode()):
                continue
            with abs_p.open("rb") as src_fp:
                while chunk := src_fp.read(65536):
                    if not _emit(out_fp, chunk):
                        break
            _emit(out_fp, b"\n")
        if written == 0:
            _emit(out_fp, "无输出日志\n".encode())
    return rel_path, written, hasher.hexdigest()


def read_log_page(storage_path: str, *, offset: int = 0, limit_bytes: int = 32768) -> dict[str, Any]:
    """按字节偏移分页读取已脱敏日志文件。"""
    path = resolve_artifact_path(storage_path)
    if not path.exists():
        return {"offset": offset, "next_offset": offset, "total_bytes": 0, "has_more": False, "content": ""}

    total_bytes = path.stat().st_size
    safe_offset = max(0, min(offset, total_bytes))
    safe_limit = max(256, min(limit_bytes, 512 * 1024))
    with path.open("rb") as fp:
        fp.seek(safe_offset)
        chunk = fp.read(safe_limit)
    text, consumed = codecs.utf_8_decode(chunk, "replace", safe_offset + len(chunk) >= total_bytes)
    next_offset = safe_offset + consumed
    return {
        "offset": safe_offset,
        "next_offset": next_offset,
        "total_bytes": total_bytes,
        "has_more": next_offset < total_bytes,
        "content": text,
    }


async def stream_log_sse(
    *, read_state, offset: int = 0, poll_interval: float = 0.5, max_seconds: float = 3600.0,
) -> AsyncIterator[str]:
    """分批回放已脱敏日志，先确认终态再读尾页，定期重新认证。"""
    clock = asyncio.get_running_loop().time
    deadline = clock() + max_seconds
    heartbeat = clock() + 10
    cursor = offset
    path = ""
    refresh_at = 0.0
    finished = False
    delay = poll_interval
    while clock() < deadline:
        if clock() >= refresh_at:
            try:
                current, finished = await asyncio.to_thread(read_state)
            except AppError:
                yield "event: denied\ndata: {}\n\n"
                return
            if path and current != path:
                yield "event: reset\ndata: {}\n\n"
                return
            path = current
            refresh_at = clock() + 3
        if path:
            page = await asyncio.to_thread(read_log_page, path, offset=cursor, limit_bytes=65536)
            if page["total_bytes"] < cursor:
                yield "event: reset\ndata: {}\n\n"
                return
            if page["content"]:
                cursor = page["next_offset"]
                yield f"event: log\ndata: {json.dumps(page, ensure_ascii=False)}\n\n"
                delay = poll_interval
            if page["has_more"]:
                continue
        if finished:
            yield f"event: done\ndata: {json.dumps({'offset': cursor, 'total_bytes': cursor})}\n\n"
            return
        if clock() >= heartbeat:
            yield ": heartbeat\n\n"
            heartbeat = clock() + 10
        await asyncio.sleep(delay)
        delay = min(delay * 1.5, 2)
    yield "event: reconnect\ndata: {}\n\n"
