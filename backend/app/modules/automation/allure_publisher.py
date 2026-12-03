"""真实 Allure 2 报告聚合生成、不可变发布包打包与统一口径统计模块（CI-3 / CI-4）。

核心职责：
1. 聚合单次流水线所有步骤产出的 Allure Results 目录，避免仅取首个目录造成分片遗漏；
2. 仅从同一 pipeline_id + environment_id 范围复制上一次已发布版本的 history/ 目录；
3. 调用固定版本 Allure 2 CLI 生成静态报告，校验 index.html/widgets/summary.json/data 后原子落盘为不可变目录；
4. 分别产出原始 Results ZIP 与完整静态报告 ZIP（严禁把 index.html 重命名为 zip）；
5. 以 Allure widgets/summary.json 为单一权威口径计算通过率（分母不含 skipped，零用例返回 N/A），同时保留原始重试次数对账。
"""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import tempfile
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.storage import ALLURE_DEDICATED_PREFIX, get_allure_reports_root
from app.modules.automation.reporters import ParsedTestCaseResult, find_allure_cli
from app.modules.reports.allure_delivery import generate_gzip_sidecars


@dataclass(slots=True)
class PublishedAllurePackage:
    report_dir_rel_path: str
    index_rel_path: str
    bundle_zip_bytes: bytes
    results_zip_bytes: bytes
    file_count: int
    total_size_bytes: int
    allure_version: str
    widgets_summary: dict[str, Any]
    raw_result_file_count: int


def build_canonical_summary(
    *,
    widgets_summary: dict[str, Any] | None,
    parsed_cases: list[ParsedTestCaseResult],
    raw_attempt_count: int | None = None,
    pipeline_status: str = "",
) -> dict[str, Any]:
    """构建单一权威测试汇总口径（优先 Allure widgets/summary.json，失败时退回 JUnit/原始统计）。"""
    stat = (widgets_summary or {}).get("statistic") if isinstance(widgets_summary, dict) else None
    if isinstance(stat, dict) and any(k in stat for k in ("passed", "failed", "broken", "skipped", "unknown")):
        passed = int(stat.get("passed") or 0)
        failed = int(stat.get("failed") or 0)
        broken = int(stat.get("broken") or 0)
        skipped = int(stat.get("skipped") or 0)
        unknown = int(stat.get("unknown") or 0)
        source = "allure_widgets_summary"
    else:
        passed = sum(1 for c in parsed_cases if c.status == "passed")
        failed = sum(1 for c in parsed_cases if c.status == "failed")
        broken = sum(1 for c in parsed_cases if c.status == "error")
        skipped = sum(1 for c in parsed_cases if c.status == "skipped")
        unknown = sum(1 for c in parsed_cases if c.status not in {"passed", "failed", "error", "skipped"})
        source = "junit_raw_fallback"

    total = passed + failed + broken + skipped + unknown
    eligible_total = passed + failed + broken + unknown
    pass_rate = round((passed / eligible_total) * 100.0, 2) if eligible_total > 0 else None
    pass_rate_display = f"{pass_rate:.2f}%" if pass_rate is not None else "N/A"

    attempts = raw_attempt_count if raw_attempt_count is not None else len(parsed_cases)
    retry_count = max(0, attempts - total) if attempts > 0 and total > 0 else 0
    time_block = (widgets_summary or {}).get("time") if isinstance(widgets_summary, dict) else None
    test_duration_ms = int(time_block.get("duration") or 0) if isinstance(time_block, dict) else 0
    return {
        "source": source,
        "total": total,
        "passed": passed,
        "failed": failed,
        "broken": broken,
        "skipped": skipped,
        "unknown": unknown,
        "eligible_total": eligible_total,
        "denominator_label": "passed + failed + broken + unknown (不含 skipped)",
        "pass_rate": pass_rate,
        "pass_rate_display": pass_rate_display,
        "raw_attempt_count": attempts,
        "retry_count": retry_count,
        "junit_case_count": len(parsed_cases),
        "test_duration_ms": test_duration_ms,
        "pipeline_status": pipeline_status,
    }


def _zip_directory_bytes(root_dir: Path) -> bytes:
    buf = io.BytesIO()
    resolved_root = root_dir.resolve()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(resolved_root.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            resolved = path.resolve()
            if not resolved.is_relative_to(resolved_root):
                continue
            zf.write(resolved, arcname=resolved.relative_to(resolved_root).as_posix())
    return buf.getvalue()


def _stage_merged_results(
    results_dirs: list[Path],
    prior_history_dir: Path | None,
    merged_dir: Path,
) -> int:
    """将多个分片 Allure Results 目录合并至临时暂存目录，并按需拷贝同作用域 history/。"""
    merged_dir.mkdir(parents=True, exist_ok=True)
    result_file_count = 0
    for idx, src_dir in enumerate(results_dirs):
        if not src_dir.exists() or not src_dir.is_dir():
            continue
        resolved_src = src_dir.resolve()
        for item in sorted(resolved_src.iterdir()):
            if item.is_symlink() or not item.is_file():
                continue
            resolved_item = item.resolve()
            if not resolved_item.is_relative_to(resolved_src):
                continue
            target_name = item.name
            dest = merged_dir / target_name
            if dest.exists():
                dest = merged_dir / f"shard{idx}_{target_name}"
            shutil.copy2(resolved_item, dest)
            if item.name.endswith("-result.json"):
                result_file_count += 1

    if prior_history_dir is not None and prior_history_dir.is_dir():
        dest_history = merged_dir / "history"
        dest_history.mkdir(parents=True, exist_ok=True)
        resolved_hist = prior_history_dir.resolve()
        for hfile in sorted(resolved_hist.iterdir()):
            if hfile.is_symlink() or not hfile.is_file():
                continue
            if hfile.resolve().is_relative_to(resolved_hist):
                shutil.copy2(hfile, dest_history / hfile.name)
    return result_file_count


def _validate_generated_bundle(out_dir: Path) -> tuple[dict[str, Any], int, int]:
    """校验 Allure 2 生成结果完整性（index.html、widgets/summary.json、data/ 与静态资源）。"""
    index_file = out_dir / "index.html"
    summary_file = out_dir / "widgets" / "summary.json"
    data_dir = out_dir / "data"
    if not index_file.is_file():
        raise RuntimeError("Allure CLI 未生成 index.html")
    if not summary_file.is_file():
        raise RuntimeError("Allure CLI 产物缺少 widgets/summary.json")
    if not data_dir.is_dir():
        raise RuntimeError("Allure CLI 产物缺少 data/ 目录")

    has_static = any(out_dir.rglob("*.js")) or any(out_dir.rglob("*.css"))
    if not has_static:
        raise RuntimeError("Allure CLI 产物缺少前端 JS/CSS 静态资源")

    widgets_summary = json.loads(summary_file.read_text(encoding="utf-8"))
    files = [p for p in out_dir.rglob("*") if p.is_file() and not p.is_symlink()]
    total_size = sum(p.stat().st_size for p in files)
    return widgets_summary, len(files), total_size


def generate_and_package_allure(
    *,
    results_dirs: list[Path],
    project_id: int,
    run_id: int,
    prior_history_dir: Path | None = None,
    timeout_seconds: int = 120,
) -> PublishedAllurePackage:
    """聚合全部 Allure Results、调用真实 Allure 2 CLI 生成并原子发布不可变报告目录与 ZIP。"""
    allure_bin = find_allure_cli()
    if not allure_bin:
        raise RuntimeError("未检测到已安装的 Allure CLI（请安装 allure 或配置 ALLURE_CLI_PATH）")

    ver_proc = subprocess.run([allure_bin, "--version"], capture_output=True, text=True, timeout=15, check=False)
    allure_version = (ver_proc.stdout or ver_proc.stderr or "unknown").strip().splitlines()[0]

    report_root = get_allure_reports_root().resolve()
    parent_dir = (report_root / f"project_{project_id}" / "runs").resolve()
    if not parent_dir.is_relative_to(report_root):
        raise ValueError("非法 Allure 报告输出目录")
    parent_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix=f"atp_allure_{run_id}_") as tmp:
        tmp_root = Path(tmp)
        merged_dir = tmp_root / "merged_results"
        raw_count = _stage_merged_results(results_dirs, prior_history_dir, merged_dir)
        if raw_count == 0:
            raise RuntimeError("所有步骤均未产出真实 Allure 结果文件（*-result.json）")

        results_zip_bytes = _zip_directory_bytes(merged_dir)
        staging_out = parent_dir / f".staging_run_{run_id}_{uuid.uuid4().hex[:8]}"
        sub_rel = Path(f"project_{project_id}") / "runs" / f"run_{run_id}_{uuid.uuid4().hex[:8]}"
        final_abs = (report_root / sub_rel).resolve()
        if not final_abs.is_relative_to(report_root):
            raise ValueError("非法不可变 Allure 报告路径")

        try:
            proc = subprocess.run(
                [allure_bin, "generate", str(merged_dir), "-o", str(staging_out), "--clean"],
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or "").strip()
                raise RuntimeError(f"Allure CLI 生成报告失败（exit={proc.returncode}）：{err[:500]}")

            widgets_summary, file_count, total_size = _validate_generated_bundle(staging_out)
            bundle_zip_bytes = _zip_directory_bytes(staging_out)
            # 在原子发布前为可压缩文本资产生成匹配的 .gz 伴生文件（不影响原始可下载 ZIP）
            generate_gzip_sidecars(staging_out)
            # 原子重命名：校验与预压缩完全通过后才对外可见
            staging_out.rename(final_abs)
        except Exception:
            shutil.rmtree(staging_out, ignore_errors=True)
            raise

    final_rel_str = f"{ALLURE_DEDICATED_PREFIX}{sub_rel.as_posix()}"
    return PublishedAllurePackage(
        report_dir_rel_path=final_rel_str,
        index_rel_path=f"{final_rel_str}/index.html",
        bundle_zip_bytes=bundle_zip_bytes,
        results_zip_bytes=results_zip_bytes,
        file_count=file_count,
        total_size_bytes=total_size,
        allure_version=allure_version,
        widgets_summary=widgets_summary,
        raw_result_file_count=raw_count,
    )


def compute_bytes_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
