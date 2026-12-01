"""原生多步骤流水线 DAG 解析、环路校验、拓扑分层、变量替换与失败重跑子图计算。

支持平台通用 YAML / JSON 与 Taskfile.yml 声明式格式，不强绑定单一构建工具。
DAG 校验语义参考 doit (MIT, pydoit/doit 645510f8)。
"""
from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from typing import Any

import yaml

from app.core.errors import AppError
from app.modules.automation.schemas import PipelineStepSpec

# 需要人工审批的高危命令模式（防止 Agent 或误操作对宿主机产生破坏）
DANGEROUS_COMMAND_PATTERNS = (
    re.compile(r"\brm\s+-[a-zA-Z]*r[a-zA-Z]*f?\s+(/|\~|\$HOME)\b"),
    re.compile(r"\bsudo\b"),
    re.compile(r"\b(mkfs|dd\s+if=|shutdown|reboot|halt)\b"),
    re.compile(r"\bchmod\s+-R\s+777\s+/"),
    re.compile(r"(curl|wget)[^|\n]+\|\s*(ba)?sh\b"),
    re.compile(r"\bgit\s+push\s+.*--force\b"),
)

_VAR_PATTERN = re.compile(r"\$\{\s*([a-zA-Z0-9_.-]+)\s*\}")
_COND_EQ_PATTERN = re.compile(r"^\s*([^=!]+?)\s*(==|!=)\s*['\"]?([^'\"]*)['\"]?\s*$")


@dataclass(slots=True)
class ValidatedPipelineDAG:
    """经过完整校验的流水线 DAG 计划。"""

    steps: dict[str, PipelineStepSpec]
    layers: list[list[str]]  # 分层拓扑序列：同层可并行，跨层按依赖串行
    warnings: list[str]
    requires_approval: bool


def parse_pipeline_definition(
    *,
    definition_format: str = "yaml",
    definition_yaml: str = "",
    definition_json: dict[str, Any] | None = None,
) -> list[PipelineStepSpec]:
    """解析平台 YAML / JSON 或 Taskfile.yml 为标准步骤列表。"""
    raw: dict[str, Any] = {}
    if definition_json and (definition_json.get("steps") or definition_json.get("tasks")):
        raw = definition_json
    elif definition_yaml.strip():
        try:
            loaded = yaml.safe_load(definition_yaml)
        except yaml.YAMLError as exc:
            raise AppError(400, "INVALID_PIPELINE_YAML", f"流水线 YAML 解析失败：{exc}") from exc
        if not isinstance(loaded, dict):
            raise AppError(400, "INVALID_PIPELINE_YAML", "流水线定义根节点必须为映射对象")
        raw = loaded
    else:
        raise AppError(400, "EMPTY_PIPELINE_DEFINITION", "流水线必须至少包含一个执行步骤")

    # 兼容 Taskfile.yml (`tasks: { build: { cmds: [...], deps: [...] } }`)
    if definition_format == "taskfile" or ("tasks" in raw and "steps" not in raw):
        return _parse_taskfile_dict(raw)

    raw_steps = raw.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise AppError(400, "EMPTY_PIPELINE_STEPS", "流水线 steps 必须为非空列表")

    steps: list[PipelineStepSpec] = []
    for idx, item in enumerate(raw_steps):
        if not isinstance(item, dict):
            raise AppError(400, "INVALID_STEP", f"第 {idx + 1} 个步骤格式错误")
        normalized = dict(item)
        if not normalized.get("name"):
            normalized["name"] = normalized.get("id") or f"step-{idx + 1}"
        steps.append(PipelineStepSpec.model_validate(normalized))
    return steps


def _parse_taskfile_dict(raw: dict[str, Any]) -> list[PipelineStepSpec]:
    tasks = raw.get("tasks")
    if not isinstance(tasks, dict) or not tasks:
        raise AppError(400, "INVALID_TASKFILE", "Taskfile 缺少有效的 tasks 定义")

    steps: list[PipelineStepSpec] = []
    for task_key, body in tasks.items():
        if not isinstance(body, dict):
            continue
        cmds = body.get("cmds") or []
        if isinstance(cmds, str):
            cmds = [cmds]
        cmd_parts: list[str] = []
        for c in cmds:
            if isinstance(c, str):
                cmd_parts.append(c)
            elif isinstance(c, dict) and c.get("cmd"):
                cmd_parts.append(str(c["cmd"]))
        command_str = " && ".join(cmd_parts) if cmd_parts else "true"
        deps_raw = body.get("deps") or []
        deps = [d["task"] if isinstance(d, dict) and "task" in d else str(d) for d in deps_raw]
        steps.append(
            PipelineStepSpec(
                id=str(task_key),
                name=str(body.get("desc") or task_key),
                command=command_str,
                depends_on=deps,
                working_dir=str(body.get("dir") or ""),
                env={str(k): str(v) for k, v in (body.get("env") or {}).items()},
            )
        )
    if not steps:
        raise AppError(400, "INVALID_TASKFILE", "Taskfile 未解析出有效步骤")
    return steps


def detect_dangerous_command(command: str | list[str]) -> str | None:
    """检查命令是否命中高危操作模式；命中时返回原因说明。"""
    cmd_text = " ".join(command) if isinstance(command, list) else command
    for pattern in DANGEROUS_COMMAND_PATTERNS:
        if pattern.search(cmd_text):
            return f"检测到高危命令模式（{pattern.pattern}），需人工审批后方可执行"
    return None


def validate_pipeline_dag(steps: list[PipelineStepSpec]) -> ValidatedPipelineDAG:
    """执行步骤唯一性校验、依赖存在性校验、Kahn 拓扑分层与环路检测。"""
    step_map: dict[str, PipelineStepSpec] = {}
    errors: list[str] = []
    warnings: list[str] = []
    requires_approval = False

    for step in steps:
        if step.id in step_map:
            errors.append(f"步骤 ID 重复：{step.id}")
            continue
        step_map[step.id] = step
        danger = detect_dangerous_command(step.command)
        if danger:
            requires_approval = True
            warnings.append(f"步骤 {step.id}: {danger}")

    indegree: dict[str, int] = {sid: 0 for sid in step_map}
    children: dict[str, list[str]] = {sid: [] for sid in step_map}

    for step in step_map.values():
        for dep in step.depends_on:
            if dep == step.id:
                errors.append(f"步骤 {step.id} 不能依赖自身")
            elif dep not in step_map:
                errors.append(f"步骤 {step.id} 依赖的前置步骤不存在：{dep}")
            else:
                indegree[step.id] += 1
                children[dep].append(step.id)

    if errors:
        raise AppError(400, "PIPELINE_DAG_INVALID", "；".join(errors))

    # Kahn 算法分层拓扑排序（同层步骤可并行执行）
    layers: list[list[str]] = []
    ready = deque(sorted(sid for sid, deg in indegree.items() if deg == 0))
    visited = 0

    while ready:
        layer_size = len(ready)
        current_layer: list[str] = []
        for _ in range(layer_size):
            node = ready.popleft()
            current_layer.append(node)
            visited += 1
            for child in sorted(children[node]):
                indegree[child] -= 1
                if indegree[child] == 0:
                    ready.append(child)
        layers.append(current_layer)

    if visited != len(step_map):
        cycle_nodes = sorted(sid for sid, deg in indegree.items() if deg > 0)
        raise AppError(400, "PIPELINE_DAG_CYCLE", f"流水线存在依赖环路，涉及步骤：{', '.join(cycle_nodes)}")

    return ValidatedPipelineDAG(
        steps=step_map,
        layers=layers,
        warnings=warnings,
        requires_approval=requires_approval,
    )


def compute_rerun_step_keys(
    dag: ValidatedPipelineDAG,
    previous_step_statuses: dict[str, str],
) -> set[str]:
    """计算“从失败步骤重新执行”需要运行的步骤集合（失败/取消/超时/未执行步骤及其全部下游）。"""
    children: dict[str, list[str]] = {sid: [] for sid in dag.steps}
    for step in dag.steps.values():
        for dep in step.depends_on:
            children[dep].append(step.id)

    to_run: set[str] = set()
    queue: deque[str] = deque()
    for sid in dag.steps:
        prev_status = previous_step_statuses.get(sid)
        if prev_status != "succeeded":
            to_run.add(sid)
            queue.append(sid)

    while queue:
        cur = queue.popleft()
        for child in children.get(cur, []):
            if child not in to_run:
                to_run.add(child)
                queue.append(child)
    return to_run


def render_template(text: str, context: dict[str, Any]) -> str:
    """安全渲染 ${params.x} / ${env.x} / ${steps.<id>.outputs.<k>} 变量模板。"""
    def _lookup(match: re.Match[str]) -> str:
        key_path = match.group(1)
        cur: Any = context
        for part in key_path.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return match.group(0)
        return str(cur)

    return _VAR_PATTERN.sub(_lookup, text)


def evaluate_step_condition(
    condition: str,
    *,
    any_upstream_failed: bool,
    context: dict[str, Any],
) -> bool:
    """安全求值步骤执行条件（禁用 eval）。"""
    cond = (condition or "on_success").strip()
    if cond == "always":
        return True
    if cond == "on_success":
        return not any_upstream_failed
    if cond == "on_failure":
        return any_upstream_failed

    rendered = render_template(cond, context).strip()
    m = _COND_EQ_PATTERN.match(rendered)
    if m:
        lhs, op, rhs = m.group(1).strip(), m.group(2), m.group(3).strip()
        if op == "==":
            return lhs == rhs
        return lhs != rhs
    return not any_upstream_failed
