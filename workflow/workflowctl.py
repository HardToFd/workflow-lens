#!/usr/bin/env python3
"""Inspect and validate the workflow without loading the complete documentation set."""

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from .core import MANIFEST, STAGES, can_transition, stage_definition, validate_task_id
    from .delivery import check_delivery, record_delivery
    from .submission import check_submission
    from .lifecycle import read_lifecycle
    from .rework import check_rework, record_rework
    from .metrics_store import metrics_lock
    from .metrics_summary import summarize_metrics
    from .efficiency import check_efficiency
    from .sync_merged import sync_merged
    from .fast_track import (
        close_fast_track,
        escalate_fast_track,
        fast_track_doc_path,
        read_fast_track,
        start_fast_track,
    )
    from .token_usage import (
        collect_runtime_usage,
        current_antigravity_conversation_ids,
        current_claude_session_files,
        current_claude_session_ids,
        current_codex_session_ids,
        current_omp_session_files,
        default_antigravity_dir,
        default_claude_dir,
        default_codex_home,
    )
except ImportError:
    from core import MANIFEST, STAGES, can_transition, stage_definition, validate_task_id
    from delivery import check_delivery, record_delivery
    from submission import check_submission
    from lifecycle import read_lifecycle
    from rework import check_rework, record_rework
    from metrics_store import metrics_lock
    from metrics_summary import summarize_metrics
    from efficiency import check_efficiency
    from sync_merged import sync_merged
    from fast_track import (
        close_fast_track,
        escalate_fast_track,
        fast_track_doc_path,
        read_fast_track,
        start_fast_track,
    )
    from token_usage import (
        collect_runtime_usage,
        current_antigravity_conversation_ids,
        current_claude_session_files,
        current_claude_session_ids,
        current_codex_session_ids,
        current_omp_session_files,
        default_antigravity_dir,
        default_claude_dir,
        default_codex_home,
    )


ROOT = Path(__file__).resolve().parent.parent
TOP_FIELD_RE = re.compile(r"^- (?P<label>环节|状态|闸口A|闸口B|NOT_RUN 确认):\s*(?P<value>.*)$")
METRIC_SECTION_RE = re.compile(
    r"(?ms)^## (?P<stage>S[1-6]) · 尝试 (?P<attempt>\d+)\n(?P<body>.*?)(?=^## |\Z)"
)
METRIC_OUTCOMES = ("PASS", "FAIL", "NOT_RUN", "BLOCKED", "CANCELLED")
METRIC_TIMEZONE = timezone(timedelta(hours=8))


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _markdown_value(value: Any) -> str:
    text = str(value or "").strip()
    # 历史状态表允许整格使用 Markdown 代码样式；它不是项目注册名的一部分。
    quoted = re.fullmatch(r"(`+)(.*?)\1", text)
    return quoted.group(2).strip() if quoted else text


def parse_state(path: Path) -> Dict[str, Any]:
    if path.suffix.lower() == ".json":
        data = json.loads(_read_text(path))
        if not isinstance(data, dict):
            raise ValueError("state.json must contain an object")
        return data
    result = {}  # type: Dict[str, Any]
    projects = []  # type: List[Dict[str, str]]
    headers = []  # type: List[str]
    in_top = True
    for raw in _read_text(path).splitlines():
        if raw.startswith("## "):
            in_top = False
        match = TOP_FIELD_RE.match(raw)
        if match and in_top:
            result[match.group("label")] = _markdown_value(match.group("value"))
        stripped = raw.strip()
        if not (stripped.startswith("|") and stripped.endswith("|")):
            headers = []
            continue
        cells = [_markdown_value(cell) for cell in stripped[1:-1].split("|")]
        if "项目" in cells and "阶段" in cells and ("行状态" in cells or "状态" in cells):
            # 旧需求使用“状态”列，与顶层状态分开，统一提供项目行状态。
            headers = ["行状态" if cell == "状态" else cell for cell in cells]
            continue
        if headers and len(cells) == len(headers) and not all(set(cell) <= set("-:") for cell in cells):
            projects.append(dict(zip(headers, cells)))
    result["projects"] = projects
    return result


def state_for(task_id: str, root: Path) -> Dict[str, Any]:
    task = root / "work" / task_id
    for name in ("state.json", "state.md"):
        path = task / name
        if path.is_file():
            state = parse_state(path)
            state["_path"] = str(path.relative_to(root)).replace("\\", "/")
            return state
    return {"环节": "S1", "状态": "未初始化", "projects": [], "_path": None}


def _project_name(row: Dict[str, Any]) -> str:
    name = _markdown_value(row.get("project") or row.get("项目"))
    if not name or any(ord(character) < 32 for character in name):
        raise ValueError("project state row has an invalid name")
    return name


def _route_status(value: Any) -> str:
    text = _markdown_value(value)
    if re.match(r"^(?:BLOCKED\b|阻塞|挂起)", text, re.IGNORECASE):
        return "BLOCKED"
    if re.match(r"^(?:等待|WAITING\b)", text, re.IGNORECASE):
        return "WAITING"
    if re.match(r"^(?:(?:已完成|完成|已归档|已验收|只读验证完成)(?:$|[（(，,；;。.:：])|COMPLETE(?:D)?\b|ARCHIVED\b)", text, re.IGNORECASE):
        return "COMPLETE"
    return "READY"


def select_route(state: Dict[str, Any], project: Optional[str] = None) -> Dict[str, Any]:
    """Select one executable project, or expose the requirement's actual waiting state."""
    top_stage = _markdown_value(state.get("stage") or state.get("环节") or "S1")
    if top_stage not in STAGES:
        raise ValueError("state contains unknown stage: " + top_stage)
    top_status = state.get("状态") or state.get("status") or "进行中"
    if top_stage in ("S1", "S2"):
        if project is not None:
            raise ValueError("S1/S2 are requirement-level stages; omit --project")
        status = _route_status(top_status)
        return {"stage": top_stage, "project": None, "state": top_status,
                "runnable": status == "READY", "route_status": status}
    rows = state.get("projects", [])
    if not rows:
        raise ValueError("state has no project rows after S1; complete the project state table")
    routes = []
    names = set()
    for row in rows:
        name = _project_name(row)
        if name in names:
            raise ValueError("duplicate project state row: " + name)
        names.add(name)
        stage = _markdown_value(row.get("stage") or row.get("phase") or row.get("阶段") or top_stage)
        if stage not in STAGES:
            raise ValueError("project contains unknown stage: " + name + ": " + stage)
        if stage in ("S1", "S2"):
            raise ValueError("project returned to a requirement-level stage; update the task stage before continuing")
        row_state = row.get("row_status") or row.get("行状态") or row.get("状态") or top_status
        status = _route_status(row_state)
        if stage == "S6" and _route_status(top_status) == "COMPLETE" and status == "READY":
            status = "COMPLETE"
        routes.append({"stage": stage, "project": name, "state": row_state,
                       "runnable": status == "READY", "route_status": status})
    if any(route["stage"] != "S6" and route["route_status"] != "COMPLETE" for route in routes):
        for route in routes:
            if route["stage"] == "S6" and route["runnable"]:
                route.update(runnable=False, route_status="WAITING", state="等待其他项目完成交付后统一归档")
    if project is not None:
        selected_name = _markdown_value(project)
        selected = next((route for route in routes if route["project"] == selected_name), None)
        if selected is None:
            raise ValueError("project is not declared in this task: " + selected_name)
        return selected
    ready = [route for route in routes if route["runnable"]]
    if ready:
        return min(ready, key=lambda route: STAGES.index(route["stage"]))
    status = "BLOCKED" if any(route["route_status"] == "BLOCKED" for route in routes) else (
        "WAITING" if any(route["route_status"] == "WAITING" for route in routes) else "COMPLETE"
    )
    # S6 即使全部完成也保留归档上下文，供核对待人工清理的项目资源。
    archive = all(route["stage"] == "S6" for route in routes)
    return {"stage": "S6" if archive else None, "project": None,
            "state": {"BLOCKED": "BLOCKED", "WAITING": "等待闸口", "COMPLETE": "完成"}[status],
            "runnable": False, "route_status": status}


def _artifact(root: Path, task_id: str, template: str) -> str:
    return template.replace("<id>", task_id)


def _enabled_stage_skills(root: Path, stage: str) -> List[str]:
    registry = root / "config" / "skills.md"
    if not registry.is_file():
        return []
    rows = []
    in_table = False
    for raw in _read_text(registry).splitlines():
        if raw.strip() == "## 当前挂载表":
            in_table = True
            continue
        if not in_table or not raw.strip().startswith("|"):
            continue
        cells = [cell.strip().strip("`") for cell in raw.strip()[1:-1].split("|")]
        if len(cells) != 4 or cells[0] in ("技能文件", "----------"):
            continue
        mounts = [item.strip() for item in cells[1].split(",")]
        if stage in mounts and cells[3] == "启用":
            rows.append(cells[0])
    return rows


def _metric_now() -> str:
    return datetime.now(METRIC_TIMEZONE).replace(microsecond=0).isoformat()


def _normalize_metric_timestamp(value: str) -> str:
    return _parse_utc(value).astimezone(METRIC_TIMEZONE).replace(microsecond=0).isoformat()


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def _metrics_path(root: Path, task_id: str) -> Path:
    return root / "work" / task_id / "metrics.md"


def efficiency_status(task_id: str, root: Path, started_at: Optional[str] = None) -> Dict[str, Any]:
    valid, reason = validate_task_id(task_id)
    if not valid:
        raise ValueError(reason)
    try:
        return check_efficiency(task_id, root, started_at or _metric_now(),
                                check_delivery(task_id, root, state_for(task_id, root)))
    except (OSError, ValueError):
        # 辅助检查不得把已经持久化成功的阶段记录变成命令失败。
        return {"status": "NOT_AVAILABLE", "score": None,
                "baseline": {"valid": False, "issues": ["评分材料读取失败，请检查状态和交付记录"]},
                "reasons": ["评分材料读取失败，请检查状态和交付记录"]}


def _metrics_template(task_id: str) -> str:
    return """# 需求过程度量：{task_id}

> 本文件仅属于 `work/{task_id}/` 过程产物，不得加入任何目标项目的需求分支、commit、MR/PR 或正式变更文档。

## 统一口径

- 开始和结束时间统一显示为 UTC+8 的 ISO 8601 时间（`+08:00`），实际时刻和墙钟用时不变。
- 自动采集优先级：Codex（`token_count.info.last_token_usage`）→ Antigravity（`transcript.jsonl`）→ Claude Code（`message.usage`）→ OMP（`usage` / `model_usage`），按阶段窗口去重汇总。其他环境可显式传入精确值。`cached input` 是 input 的子集，`reasoning` 是 output 的子集，总量不得重复相加。取不到精确值时写 `NOT_AVAILABLE`，不得用 0 冒充。
- 回流用 `rework-record` 登记唯一事件及类型/回路/验收证据；同一事件经过多个阶段不重复计数，只有实现缺陷的 S4→S3 事件计入 L1。
- 旧返工次数、产出/返工单元和效率比仅作兼容字段，不对阶段数字取 max 或求和推断事件数，不将单元比作为质量或效率排名。
- 用时是 `metrics-start` 至阶段退出的墙钟区间，含等待；并行区间可能重叠，合计不等于需求历时/人工工时。有证据时填写等待秒数，否则 NOT_AVAILABLE；缺失时间和 Token 均不按零汇总。

## 阶段记录

""".format(task_id=task_id)


def _metric_marker_path(root: Path, task_id: str, stage: str, project: Optional[str] = None) -> Path:
    # 项目名只作为精确身份参与摘要，不作为路径片段，避免名称导致目录穿越或平台差异。
    suffix = "-" + hashlib.sha256(project.encode("utf-8")).hexdigest()[:20] if project else ""
    return root / "work" / task_id / "scratch" / "metrics" / (stage + suffix + "-active.json")


def _active_metric_markers(root: Path, task_id: str):
    directory = root / "work" / task_id / "scratch" / "metrics"
    if not directory.is_dir():
        return []
    result = []
    for path in sorted(directory.glob("*-active.json")):
        active = json.loads(_read_text(path))
        if not isinstance(active, dict) or active.get("schema_version") != 1 or active.get("stage") not in STAGES:
            raise ValueError("invalid active metrics marker: " + path.name)
        result.append((path, active))
    return result


def _unfinished_metric_stages(root: Path, task_id: str, current_stage: str, project: Optional[str] = None) -> List[str]:
    current = _metric_marker_path(root, task_id, current_stage, project)
    return [active["stage"] for path, active in _active_metric_markers(root, task_id)
            if path != current and (project is None or active.get("project") in (None, project))]


def _metrics_route(task_id: str, root: Path, stage: Optional[str], project: Optional[str], starting: bool):
    if stage is not None and stage not in STAGES:
        raise ValueError("unknown stage: " + str(stage))
    state = state_for(task_id, root)
    rows = state.get("projects", [])
    # 旧多项目计时没有归属信息，只允许明确指定阶段按原需求级记录关闭，不猜测项目。
    if not starting and project is None and stage and _metric_marker_path(root, task_id, stage).is_file():
        return stage, None, _metric_marker_path(root, task_id, stage)
    route = select_route(state, project)
    if not starting and route["project"] is None and len(rows) == 1 and route["stage"] not in ("S1", "S2"):
        route = select_route(state, _project_name(rows[0]))
    selected_stage = stage or route["stage"]
    if selected_stage not in STAGES:
        raise ValueError("no executable project; use --project and --stage to close its active metrics")
    if starting and (selected_stage != route["stage"] or not route["runnable"]):
        raise ValueError("metrics-start must match an executable project stage; route is " + route["route_status"])
    if not starting and project is None:
        active_projects = {active.get("project") for _, active in _active_metric_markers(root, task_id) if active.get("project")}
        if len(active_projects) > 1:
            raise ValueError("multiple projects have active metrics; specify --project")
    selected_project = route["project"]
    marker = _metric_marker_path(root, task_id, selected_stage, selected_project)
    legacy = _metric_marker_path(root, task_id, selected_stage)
    if selected_project and not marker.is_file() and legacy.is_file() and len(rows) == 1:
        if starting:
            active = json.loads(_read_text(legacy))
            if not isinstance(active, dict) or active.get("schema_version") != 1 or active.get("stage") != selected_stage or active.get("project"):
                raise ValueError("invalid legacy metrics marker")
            active["project"] = selected_project
            _atomic_write_text(marker, json.dumps(active, ensure_ascii=False, indent=2) + "\n")
            legacy.unlink()
        else:
            return selected_stage, None, legacy
    return selected_stage, selected_project, marker


def _merge_unique(*groups: Optional[List[str]]) -> List[str]:
    result = []
    for group in groups:
        for value in group or []:
            if value and value not in result:
                result.append(value)
    return result


def _mark_shared_metric_sessions(root: Path, task_id: str, stage: str, project: Optional[str]) -> bool:
    marker = _metric_marker_path(root, task_id, stage, project)
    current = json.loads(_read_text(marker))
    for other_path, other in _active_metric_markers(root, task_id):
        if other_path == marker or other.get("project") == project:
            continue
        overlaps = any(
            set(current.get(key, [])) & set(other.get(key, []))
            for key in (
                "codex_session_ids",
                "antigravity_conversation_ids",
                "claude_session_ids",
                "claude_session_files",
                "omp_session_files",
            )
        )
        if overlaps:
            # 采集源只精确到 session；重叠项目共享同一源时无法把 Token 可靠分摊到项目。
            current["shared_session_overlap"] = True
            other["shared_session_overlap"] = True
            _atomic_write_text(other_path, json.dumps(other, ensure_ascii=False, indent=2) + "\n")
    if current.get("shared_session_overlap"):
        _atomic_write_text(marker, json.dumps(current, ensure_ascii=False, indent=2) + "\n")
    return bool(current.get("shared_session_overlap"))


def _start_stage_metrics(root: Path, task_id: str, stage: str, started_at: str, project: Optional[str] = None) -> Dict[str, Any]:
    document = _metrics_path(root, task_id)
    if not document.is_file():
        _atomic_write_text(document, _metrics_template(task_id))
    marker = _metric_marker_path(root, task_id, stage, project)
    current_codex_sessions = current_codex_session_ids()
    current_ag_sessions = [] if current_codex_sessions else current_antigravity_conversation_ids()
    current_claude_ids = [] if (current_codex_sessions or current_ag_sessions) else current_claude_session_ids()
    current_claude_files = [] if (current_codex_sessions or current_ag_sessions or current_claude_ids) else current_claude_session_files()
    current_omp_sessions = [] if (current_codex_sessions or current_ag_sessions or current_claude_ids or current_claude_files) else current_omp_session_files(
        command_hints=["metrics-start", task_id]
    )
    if marker.is_file():
        active = json.loads(_read_text(marker))
        if active.get("stage") != stage or active.get("project") != project:
            raise ValueError("active metrics marker belongs to another project or stage")
        normalized_started_at = _normalize_metric_timestamp(active["started_at"])
        marker_changed = normalized_started_at != active["started_at"]
        active["started_at"] = normalized_started_at
        tracked_codex_sessions = _merge_unique(active.get("codex_session_ids"), current_codex_sessions)
        tracked_ag_sessions = _merge_unique(active.get("antigravity_conversation_ids"), current_ag_sessions)
        tracked_claude_ids = _merge_unique(active.get("claude_session_ids"), current_claude_ids)
        tracked_claude_files = _merge_unique(active.get("claude_session_files"), current_claude_files)
        tracked_omp_sessions = _merge_unique(active.get("omp_session_files"), current_omp_sessions)
        for field_name, tracked in (
            ("codex_session_ids", tracked_codex_sessions),
            ("antigravity_conversation_ids", tracked_ag_sessions),
            ("claude_session_ids", tracked_claude_ids),
            ("claude_session_files", tracked_claude_files),
            ("omp_session_files", tracked_omp_sessions),
        ):
            if tracked != active.get(field_name, []):
                active[field_name] = tracked
                marker_changed = True
        if marker_changed:
            _atomic_write_text(marker, json.dumps(active, ensure_ascii=False, indent=2) + "\n")
        return {
            "status": "ALREADY_RUNNING",
            "stage": stage,
            "project": project,
            "attempt": active.get("attempt"),
            "codex_session_count": len(tracked_codex_sessions),
            "antigravity_session_count": len(tracked_ag_sessions),
            "claude_session_count": len(tracked_claude_ids) + len(tracked_claude_files),
            "omp_session_count": len(tracked_omp_sessions),
        }
    attempts = [int(value) for value in re.findall(r"^## " + re.escape(stage) + r" · 尝试 (\d+)$", _read_text(document), re.MULTILINE)]
    attempts.extend(active["attempt"] for _, active in _active_metric_markers(root, task_id) if active["stage"] == stage)
    active = {
        "schema_version": 1,
        "stage": stage,
        "project": project,
        "attempt": max(attempts, default=0) + 1,
        "started_at": started_at,
        "codex_session_ids": current_codex_sessions,
        "antigravity_conversation_ids": current_ag_sessions,
        "claude_session_ids": current_claude_ids,
        "claude_session_files": current_claude_files,
        "omp_session_files": current_omp_sessions,
    }
    _atomic_write_text(marker, json.dumps(active, ensure_ascii=False, indent=2) + "\n")
    return {
        "status": "STARTED",
        "stage": stage,
        "project": project,
        "attempt": active["attempt"],
        "started_at": started_at,
        "codex_session_count": len(current_codex_sessions),
        "antigravity_session_count": len(current_ag_sessions),
        "claude_session_count": len(current_claude_ids) + len(current_claude_files),
        "omp_session_count": len(current_omp_sessions),
    }


def start_stage_metrics(
    task_id: str,
    root: Path,
    stage: Optional[str],
    started_at: Optional[str],
    project: Optional[str] = None,
) -> Dict[str, Any]:
    valid, reason = validate_task_id(task_id)
    if not valid:
        raise ValueError(reason)
    with metrics_lock(root / "work" / task_id):
        selected_stage, selected_project, _ = _metrics_route(task_id, root, stage, project, starting=True)
        unfinished = _unfinished_metric_stages(root, task_id, selected_stage, selected_project)
        if unfinished:
            raise ValueError("previous stage metrics are unfinished: " + ", ".join(unfinished))
        metric_started_at = _normalize_metric_timestamp(started_at) if started_at else _metric_now()
        if selected_stage == "S3":
            document = _metrics_path(root, task_id)
            content = _read_text(document) if document.is_file() else ""
            baseline = efficiency_status(task_id, root, min(metric_started_at, _metric_now()))["baseline"]
            # 已实施的历史需求继续保留缺证据状态；新需求不得跳过实施前基准。
            if not baseline["valid"] and not re.search(r"^## S3 · 尝试 \d+\s*$", content, re.MULTILINE):
                raise ValueError("首次 S3 评分基准检查失败，请先完成 S2：" + "；".join(baseline["issues"]))
        result = _start_stage_metrics(root, task_id, selected_stage, metric_started_at, selected_project)
        result["shared_session_overlap"] = _mark_shared_metric_sessions(root, task_id, selected_stage, selected_project)
    result.update({"ok": True, "task_id": task_id})
    result["efficiency_check"] = efficiency_status(task_id, root, metric_started_at)
    return result


def _parse_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("metric timestamp must include timezone")
    return parsed


def _nonnegative(value: Optional[int], label: str) -> Optional[int]:
    if value is not None and value < 0:
        raise ValueError(label + " must be non-negative")
    return value


def _token_text(values: Dict[str, Optional[int]]) -> str:
    token_keys = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens", "total_tokens")
    if not any(values.get(key) is not None for key in token_keys):
        return "NOT_AVAILABLE"
    return (
        "input={input_tokens}, cached_input={cached_input_tokens}, output={output_tokens}, "
        "reasoning={reasoning_tokens}, total={total_tokens}"
    ).format(**{key: ("NOT_AVAILABLE" if values.get(key) is None else values[key]) for key in token_keys})


def _validate_token_values(values: Dict[str, Optional[int]], token_source: Optional[str]) -> None:
    token_keys = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens", "total_tokens")
    token_values = [values.get(key) for key in token_keys]
    if any(value is not None for value in token_values) and not token_source:
        raise ValueError("token_source is required when token values are recorded")
    if (
        values.get("cached_input_tokens") is not None
        and values.get("input_tokens") is not None
        and values["cached_input_tokens"] > values["input_tokens"]
    ):
        raise ValueError("cached_input_tokens cannot exceed input_tokens")
    if (
        values.get("reasoning_tokens") is not None
        and values.get("output_tokens") is not None
        and values["reasoning_tokens"] > values["output_tokens"]
    ):
        raise ValueError("reasoning_tokens cannot exceed output_tokens")
    if (
        values.get("total_tokens") is not None
        and values.get("input_tokens") is not None
        and values.get("output_tokens") is not None
        and values["total_tokens"] != values["input_tokens"] + values["output_tokens"]
    ):
        raise ValueError("total_tokens must equal input_tokens + output_tokens")
    if values.get("total_tokens") is None and values.get("input_tokens") is not None and values.get("output_tokens") is not None:
        values["total_tokens"] = values["input_tokens"] + values["output_tokens"]


def record_stage_metrics(
    task_id: str,
    root: Path,
    stage: Optional[str],
    outcome: str,
    input_tokens: Optional[int],
    cached_input_tokens: Optional[int],
    output_tokens: Optional[int],
    reasoning_tokens: Optional[int],
    total_tokens: Optional[int],
    token_source: Optional[str],
    rework_count: int,
    accepted_units: Optional[int],
    rework_units: Optional[int],
    note: Optional[str],
    auto_tokens: bool = True,
    codex_session_ids: Optional[List[str]] = None,
    codex_home: Optional[Path] = None,
    omp_session_files: Optional[List[str]] = None,
    omp_agent_dir: Optional[Path] = None,
    project: Optional[str] = None,
    waiting_seconds: Optional[int] = None,
    antigravity_conversation_ids: Optional[List[str]] = None,
    antigravity_dir: Optional[Path] = None,
    claude_session_ids: Optional[List[str]] = None,
    claude_session_files: Optional[List[str]] = None,
    claude_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    valid, reason = validate_task_id(task_id)
    if not valid:
        raise ValueError(reason)
    if outcome not in METRIC_OUTCOMES:
        raise ValueError("outcome must be one of " + ", ".join(METRIC_OUTCOMES))
    values = {
        "input_tokens": _nonnegative(input_tokens, "input_tokens"),
        "cached_input_tokens": _nonnegative(cached_input_tokens, "cached_input_tokens"),
        "output_tokens": _nonnegative(output_tokens, "output_tokens"),
        "reasoning_tokens": _nonnegative(reasoning_tokens, "reasoning_tokens"),
        "total_tokens": _nonnegative(total_tokens, "total_tokens"),
        "accepted_units": _nonnegative(accepted_units, "accepted_units"),
        "rework_units": _nonnegative(rework_units, "rework_units"),
    }
    _nonnegative(rework_count, "rework_count")
    _validate_token_values(values, token_source)
    with metrics_lock(root / "work" / task_id):
        selected_stage, selected_project, marker = _metrics_route(task_id, root, stage, project, starting=False)
        if not marker.is_file():
            raise ValueError("no active metrics marker for " + selected_stage + "; run metrics-start first for this project")
        marker_original = _read_text(marker)
        active = json.loads(marker_original)
        if active.get("schema_version") != 1 or active.get("stage") != selected_stage or active.get("project") != selected_project:
            raise ValueError("invalid active metrics marker for this project and stage")
    ended_at = _metric_now()
    elapsed_seconds = max(0, int((_parse_utc(ended_at) - _parse_utc(active["started_at"])).total_seconds()))
    if waiting_seconds is not None and (type(waiting_seconds) is not int or not 0 <= waiting_seconds <= elapsed_seconds):
        raise ValueError("waiting_seconds must be an integer between 0 and elapsed_seconds")
    explicit_tokens = any(
        values[key] is not None
        for key in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens", "total_tokens")
    )
    token_collection = None
    if auto_tokens and not explicit_tokens and active.get("shared_session_overlap"):
        token_source = "NOT_AVAILABLE: overlapping project timers share the same session"
    elif auto_tokens and not explicit_tokens:
        explicit_any = any([
            codex_session_ids,
            antigravity_conversation_ids,
            claude_session_ids,
            claude_session_files,
            omp_session_files,
        ])
        if explicit_any:
            selected_codex_sessions = _merge_unique(codex_session_ids)
            selected_ag_sessions = _merge_unique(antigravity_conversation_ids)
            selected_claude_ids = _merge_unique(claude_session_ids)
            selected_claude_files = _merge_unique(claude_session_files)
            selected_omp_sessions = _merge_unique(omp_session_files)
        else:
            selected_codex_sessions = _merge_unique(active.get("codex_session_ids"), current_codex_session_ids())
            selected_ag_sessions = _merge_unique(
                active.get("antigravity_conversation_ids"),
                [] if selected_codex_sessions else current_antigravity_conversation_ids(),
            )
            selected_claude_ids = _merge_unique(
                active.get("claude_session_ids"),
                [] if (selected_codex_sessions or selected_ag_sessions) else current_claude_session_ids(),
            )
            selected_claude_files = _merge_unique(
                active.get("claude_session_files"),
                [] if (selected_codex_sessions or selected_ag_sessions or selected_claude_ids) else current_claude_session_files(claude_dir=claude_dir),
            )
            current_omp_sessions = [] if (
                selected_codex_sessions or selected_ag_sessions or selected_claude_ids or selected_claude_files
            ) else current_omp_session_files(
                omp_agent_dir=omp_agent_dir,
                command_hints=["metrics-record", task_id],
            )
            selected_omp_sessions = _merge_unique(active.get("omp_session_files"), current_omp_sessions)
        token_collection = collect_runtime_usage(
            active["started_at"],
            ended_at,
            selected_codex_sessions or None,
            codex_home or default_codex_home(),
            selected_omp_sessions or None,
            omp_agent_dir,
            antigravity_conversation_ids=selected_ag_sessions or None,
            antigravity_dir=antigravity_dir or default_antigravity_dir(),
            claude_session_ids=selected_claude_ids or None,
            claude_session_files=selected_claude_files or None,
            claude_dir=claude_dir or default_claude_dir(),
        )
        if token_collection.get("available"):
            for key in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens", "total_tokens"):
                values[key] = token_collection[key]
            token_source = token_collection["source"]
        else:
            reason = str(token_collection.get("reason") or "unknown reason").replace("`", "'")
            token_source = "NOT_AVAILABLE: " + reason
    _validate_token_values(values, token_source)
    denominator = None
    efficiency = "N/A"
    if values["accepted_units"] is not None and values["rework_units"] is not None:
        denominator = values["accepted_units"] + values["rework_units"]
        if denominator:
            efficiency = "{:.2%}".format(values["accepted_units"] / denominator)
    token_text = _token_text(values)
    clean_note = (note or "无").replace("\r", " ").replace("\n", " ").strip() or "无"
    section = """## {stage} · 尝试 {attempt}

- 项目：`{project}`
- 结果：`{outcome}`
- 开始：`{started_at}`
- 结束：`{ended_at}`
- 用时：`{elapsed_seconds}` 秒
- 等待秒数：`{waiting_seconds}`
- Token 来源：`{token_source}`
- Token：`{token_text}`
- 返工次数：`{rework_count}`
- 有效产出单元：`{accepted_units}`
- 返工影响单元：`{rework_units}`
- 效率比：`{efficiency}`
- 备注：{note}

""".format(
        stage=selected_stage,
        project=selected_project or "需求级",
        attempt=active["attempt"],
        outcome=outcome,
        started_at=active["started_at"],
        ended_at=ended_at,
        elapsed_seconds=elapsed_seconds,
        waiting_seconds="NOT_AVAILABLE" if waiting_seconds is None else waiting_seconds,
        token_source=token_source or "NOT_AVAILABLE",
        token_text=token_text,
        rework_count=rework_count,
        accepted_units="N/A" if values["accepted_units"] is None else values["accepted_units"],
        rework_units="N/A" if values["rework_units"] is None else values["rework_units"],
        efficiency=efficiency,
        note=clean_note,
    )
    document = _metrics_path(root, task_id)
    # Token 收集在锁外进行；追加时再次核对 marker，避免并发关闭同一计时或覆盖另一项目记录。
    with metrics_lock(root / "work" / task_id):
        if not marker.is_file() or _read_text(marker) != marker_original:
            raise ValueError("active metrics marker changed while recording; retry with the intended --project")
        content = _read_text(document) if document.is_file() else _metrics_template(task_id)
        if re.search(r"^## " + re.escape(selected_stage) + " · 尝试 " + str(active["attempt"]) + "$", content, re.MULTILINE):
            raise ValueError("this metrics attempt is already recorded; inspect its remaining marker")
        _atomic_write_text(document, content.rstrip() + "\n\n" + section)
        marker.unlink()
    return {
        "ok": True,
        "task_id": task_id,
        "stage": selected_stage,
        "project": selected_project,
        "attempt": active["attempt"],
        "outcome": outcome,
        "elapsed_seconds": elapsed_seconds,
        "waiting_seconds": waiting_seconds,
        "efficiency": efficiency,
        "token_source": token_source or "NOT_AVAILABLE",
        "efficiency_check": efficiency_status(task_id, root, ended_at),
        "tokens": {
            key: values[key]
            for key in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens", "total_tokens")
        },
        "metrics_path": str(document.relative_to(root)).replace("\\", "/"),
    }


def backfill_stage_metrics(
    task_id: str,
    root: Path,
    stages: Optional[List[str]],
    codex_session_ids: Optional[List[str]],
    codex_home: Optional[Path],
    dry_run: bool = False,
    force: bool = False,
    omp_session_files: Optional[List[str]] = None,
    omp_agent_dir: Optional[Path] = None,
    antigravity_conversation_ids: Optional[List[str]] = None,
    antigravity_dir: Optional[Path] = None,
    claude_session_ids: Optional[List[str]] = None,
    claude_session_files: Optional[List[str]] = None,
    claude_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    valid, reason = validate_task_id(task_id)
    if not valid:
        raise ValueError(reason)
    selected_stages = stages or list(STAGES)
    unknown = [stage for stage in selected_stages if stage not in STAGES]
    if unknown:
        raise ValueError("unknown stage: " + ", ".join(unknown))
    document = _metrics_path(root, task_id)
    if not document.is_file():
        raise ValueError("metrics document does not exist: " + str(document))
    explicit_any = any([
        codex_session_ids,
        antigravity_conversation_ids,
        claude_session_ids,
        claude_session_files,
        omp_session_files,
    ])
    if explicit_any:
        session_ids = _merge_unique(codex_session_ids)
        selected_ag_ids = _merge_unique(antigravity_conversation_ids)
        selected_claude_ids = _merge_unique(claude_session_ids)
        selected_claude_files = _merge_unique(claude_session_files)
        selected_omp_sessions = _merge_unique(omp_session_files)
    else:
        session_ids = _merge_unique(current_codex_session_ids())
        selected_ag_ids = [] if session_ids else _merge_unique(current_antigravity_conversation_ids())
        selected_claude_ids = [] if (session_ids or selected_ag_ids) else _merge_unique(current_claude_session_ids())
        selected_claude_files = [] if (session_ids or selected_ag_ids or selected_claude_ids) else _merge_unique(
            current_claude_session_files(claude_dir=claude_dir)
        )
        selected_omp_sessions = [] if (session_ids or selected_ag_ids or selected_claude_ids or selected_claude_files) else _merge_unique(
            current_omp_session_files(
                omp_agent_dir=omp_agent_dir,
                command_hints=["metrics-backfill", task_id],
            )
        )
    home = codex_home or default_codex_home()
    ag_home = antigravity_dir or default_antigravity_dir()
    cl_home = claude_dir or default_claude_dir()
    results = []  # type: List[Dict[str, Any]]
    changed = 0

    def replace_section(match: re.Match) -> str:
        nonlocal changed
        stage = match.group("stage")
        attempt = int(match.group("attempt"))
        section = match.group(0)
        if stage not in selected_stages:
            return section
        started = re.search(r"(?m)^- 开始：`([^`]+)`$", section)
        ended = re.search(r"(?m)^- 结束：`([^`]+)`$", section)
        token_line = re.search(r"(?m)^- Token：`([^`]+)`$", section)
        if not started or not ended or not token_line:
            results.append({"stage": stage, "attempt": attempt, "status": "SKIPPED", "reason": "incomplete metric section"})
            return section
        if token_line.group(1) != "NOT_AVAILABLE" and not force:
            results.append({"stage": stage, "attempt": attempt, "status": "UNCHANGED", "reason": "token values already exist"})
            return section
        collection = collect_runtime_usage(
            started.group(1),
            ended.group(1),
            session_ids or None,
            home,
            selected_omp_sessions or None,
            omp_agent_dir,
            antigravity_conversation_ids=selected_ag_ids or None,
            antigravity_dir=ag_home,
            claude_session_ids=selected_claude_ids or None,
            claude_session_files=selected_claude_files or None,
            claude_dir=cl_home,
        )
        if not collection.get("available"):
            results.append(
                {
                    "stage": stage,
                    "attempt": attempt,
                    "status": "NOT_AVAILABLE",
                    "reason": collection.get("reason"),
                }
            )
            return section
        source = str(collection["source"]).replace("`", "'")
        values = {
            key: collection[key]
            for key in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens", "total_tokens")
        }
        updated = re.sub(r"(?m)^- Token 来源：`[^`]*`$", "- Token 来源：`{}`".format(source), section, count=1)
        updated = re.sub(r"(?m)^- Token：`[^`]*`$", "- Token：`{}`".format(_token_text(values)), updated, count=1)
        changed += 1
        results.append(
            {
                "stage": stage,
                "attempt": attempt,
                "status": "BACKFILLED" if not dry_run else "WOULD_BACKFILL",
                "event_count": collection["event_count"],
                "tokens": values,
            }
        )
        return updated

    content = _read_text(document)
    updated_content = METRIC_SECTION_RE.sub(replace_section, content)
    if changed and not dry_run:
        with metrics_lock(root / "work" / task_id):
            if _read_text(document) != content:
                raise ValueError("metrics document changed during backfill; retry without overwriting newer records")
            _atomic_write_text(document, updated_content)
    return {
        "ok": True,
        "task_id": task_id,
        "dry_run": dry_run,
        "changed": 0 if dry_run else changed,
        "would_change": changed,
        "results": results,
        "metrics_path": str(document.relative_to(root)).replace("\\", "/"),
    }


def _project_context_files(root: Path, state: Dict[str, Any], stage: str) -> List[str]:
    index_path = root / "config" / "projects" / "index.json"
    if not index_path.is_file():
        return ["config/projects.md"]
    relative_index = "config/projects/index.json"
    if stage == "S1":
        return [relative_index]
    index = json.loads(_read_text(index_path))
    entries = {item["name"]: item for item in index.get("projects", []) if isinstance(item, dict) and "name" in item}
    selected = []
    projects = state.get("projects", [])
    if not projects:
        raise ValueError("state has no project rows after S1; complete the project state table")
    for project in projects:
        name = _markdown_value(project.get("project") or project.get("项目"))
        if name in entries:
            selected.append(entries[name]["detail"])
            continue
        # 工作流维护需求以自身目录为目标，不要求伪造一个业务项目注册项。
        directory = _markdown_value(project.get("workdir") or project.get("工作目录"))
        if name == root.resolve().name and directory and (root / directory).resolve() == root.resolve():
            selected.append("AGENTS.md")
            continue
        raise ValueError("unregistered project in state: " + (name or "<missing name>"))
    return list(dict.fromkeys(selected))


def _extension_context_files(root: Path, project_files: List[str], stage: str) -> List[str]:
    if stage not in ("S3", "S4", "S5", "S6"):
        return []
    result = []
    for relative in project_files:
        if not relative.endswith(".json") or relative.endswith("index.json"):
            continue
        data = json.loads(_read_text(root / relative))
        for name in data.get("extensions", []):
            candidates = (
                "workflow/extensions/{}/SKILL.md".format(name),
                "workflow/extensions/{}.md".format(name),
            )
            match = next((candidate for candidate in candidates if (root / candidate).is_file()), None)
            if match:
                result.append(match)
            else:
                raise ValueError("configured extension not found: " + str(name))
    return list(dict.fromkeys(result))


def context(task_id: str, root: Path, project: Optional[str] = None) -> Dict[str, Any]:
    valid, reason = validate_task_id(task_id)
    if not valid:
        raise ValueError(reason)
    state = state_for(task_id, root)
    ft_doc = fast_track_doc_path(root, task_id)
    if state.get("_path") is None and ft_doc.is_file():
        ft = read_fast_track(ft_doc)
        ref = (MANIFEST.get("fast_track") or {}).get("reference", "workflow/references/fast-track.md")
        req = [item for item in (ref, str(ft_doc.relative_to(root)).replace("\\", "/")) if (root / item).is_file()]
        return {
            "task_id": task_id,
            "mode": "fast-track",
            "fast_track": ft,
            "stage": None,
            "stage_name": "Fast-Track 轻轨",
            "project": None if ft.get("project") in ("", "无") else ft.get("project"),
            "runnable": ft.get("status") == "ACTIVE",
            "route_status": "READY" if ft.get("status") == "ACTIVE" else "COMPLETE",
            "state": ft.get("status"),
            "required": req,
            "missing": [],
            "references_on_demand": [],
            "estimated_guidance_characters": len(_read_text(root / ref)) if (root / ref).is_file() else 0,
            "estimated_total_file_characters": sum(len(_read_text(root / p)) for p in req),
            "stage_budget_characters": MANIFEST["context_budgets"]["stage_instruction_characters"],
        }
    route = select_route(state, project)
    stage = route["stage"]
    definition = stage_definition(stage) if stage else {}
    required = [state["_path"]] if state.get("_path") else []
    if stage:
        required.append(definition["instruction"])
    required.extend(_artifact(root, task_id, item) for item in definition.get("inputs", []))
    required.extend(definition.get("policies", []))
    project_files = []
    if stage:
        project_files = _project_context_files(root, state, stage)
        if route["project"] is not None:
            selected_state = dict(state, projects=[row for row in state["projects"] if _project_name(row) == route["project"]])
            project_files = _project_context_files(root, selected_state, stage)
        required.extend(project_files)
        required.extend(_extension_context_files(root, project_files, stage))
        required.extend(_enabled_stage_skills(root, stage))
    required = list(dict.fromkeys(item for item in required if item))
    references = list(definition.get("references", []))
    existing = []
    missing = []
    total_characters = 0
    guidance_characters = 0
    for item in required:
        path = root / item
        if path.is_file():
            existing.append(item)
            size = len(_read_text(path))
            total_characters += size
            if not item.startswith(("prds/", "work/")):
                guidance_characters += size
        else:
            missing.append(item)
    return {
        "task_id": task_id,
        "stage": stage,
        "stage_name": definition.get("name"),
        "project": route["project"],
        "runnable": route["runnable"],
        "route_status": route["route_status"],
        "state": route["state"],
        "required": existing,
        "missing": missing,
        "references_on_demand": references,
        "estimated_guidance_characters": guidance_characters,
        "estimated_total_file_characters": total_characters,
        "stage_budget_characters": MANIFEST["context_budgets"]["stage_instruction_characters"],
        "delivery": check_delivery(task_id, root, state),
        "efficiency_check": efficiency_status(task_id, root),
        "lifecycle": read_lifecycle(
            _read_text(root / state["_path"]) if state.get("_path") else "",
            state.get("stage") or state.get("环节"), state.get("status") or state.get("状态"),
        ),
    }


def doctor(root: Path) -> Dict[str, Any]:
    errors = []
    warnings = []
    checked = []
    entry = root / "AGENTS.md"
    if not entry.is_file():
        errors.append("missing AGENTS.md")
    else:
        size = len(_read_text(entry))
        checked.append("AGENTS.md")
        budget = MANIFEST["context_budgets"]["entry_characters"]
        if size > budget:
            errors.append("AGENTS.md exceeds entry budget: {} > {}".format(size, budget))
    for stage, definition in MANIFEST["stages"].items():
        instruction = root / definition["instruction"]
        if not instruction.is_file():
            errors.append("missing stage instruction: " + definition["instruction"])
            continue
        checked.append(definition["instruction"])
        size = len(_read_text(instruction))
        policy_size = 0
        if size > MANIFEST["context_budgets"]["stage_instruction_characters"]:
            errors.append("{} exceeds stage budget".format(stage))
        for reference in definition.get("references", []):
            if not (root / reference).is_file():
                errors.append("missing reference: " + reference)
        for policy in definition.get("policies", []):
            if not (root / policy).is_file():
                errors.append("missing stage policy: " + policy)
            else:
                policy_size += len(_read_text(root / policy))
        if size + policy_size > MANIFEST["context_budgets"]["stage_instruction_characters"]:
            errors.append("{} instruction and required policies exceed stage budget".format(stage))
    skill_registry = root / "config" / "skills.md"
    if not skill_registry.is_file():
        errors.append("missing config/skills.md")
    else:
        checked.append("config/skills.md")
        for stage in STAGES:
            for skill in _enabled_stage_skills(root, stage):
                if not (root / skill).is_file():
                    errors.append("missing enabled skill: " + skill)
    metrics = MANIFEST.get("metrics")
    if not isinstance(metrics, dict) or metrics.get("document") != "work/<id>/metrics.md":
        errors.append("manifest metrics.document must be work/<id>/metrics.md")
    elif metrics.get("auto_collect_on_record") is not True:
        errors.append("manifest metrics.auto_collect_on_record must be true")
    elif metrics.get("display_timezone") != "UTC+08:00":
        errors.append("manifest metrics.display_timezone must be UTC+08:00")
    elif not isinstance(metrics.get("collector"), str) or not (root / metrics["collector"]).is_file():
        errors.append("manifest metrics.collector is missing")
    else:
        checked.append(metrics["collector"])
    ft_cfg = MANIFEST.get("fast_track")
    if isinstance(ft_cfg, dict):
        ft_ref = ft_cfg.get("reference")
        if not isinstance(ft_ref, str) or not (root / ft_ref).is_file():
            errors.append("missing fast_track reference: " + str(ft_ref))
        else:
            checked.append(ft_ref)
    project_index = root / "config" / "projects" / "index.json"
    if not project_index.is_file():
        warnings.append("structured project index not found; S1 falls back to config/projects.md")
    else:
        try:
            index = json.loads(_read_text(project_index))
            if index.get("schema_version") != 1 or not isinstance(index.get("projects"), list):
                errors.append("invalid structured project index")
            names = [project.get("name") for project in index.get("projects", []) if isinstance(project, dict)]
            if len(names) != len(set(names)):
                errors.append("structured project index contains duplicate names")
            for project in index.get("projects", []):
                detail = root / project["detail"]
                if not detail.is_file():
                    errors.append("missing project detail: " + project["detail"])
                else:
                    detail_data = json.loads(_read_text(detail))
                    policy = detail_data.get("approval_policy", {})
                    change_tracking = detail_data.get("change_tracking")
                    verification = detail_data.get("verification")
                    advisory_verification = detail_data.get("advisory_verification", [])
                    request_form_generation = detail_data.get("request_form_generation")
                    delivery_policy = detail_data.get("delivery_policy", {})
                    if not isinstance(delivery_policy, dict) or any(
                        not isinstance(delivery_policy.get(field, True), bool)
                        for field in ("skip_changelog", "skip_readme", "exclude_test_files", "exclude_document_files")
                    ):
                        errors.append("{} delivery_policy must contain boolean settings".format(project["name"]))
                    if not isinstance(verification, list) or not all(isinstance(command, str) and command.strip() for command in verification):
                        errors.append("{} verification must be a list of commands".format(project["name"]))
                    if not isinstance(advisory_verification, list) or not all(isinstance(command, str) and command.strip() for command in advisory_verification):
                        errors.append("{} advisory_verification must be a list of commands".format(project["name"]))
                    if request_form_generation is not None:
                        required_form_fields = ("define_path", "generated_path", "command", "overwrite_confirmation", "generated_files_policy")
                        if not isinstance(request_form_generation, dict) or request_form_generation.get("required") is not True:
                            errors.append("{} request_form_generation.required must be true".format(project["name"]))
                        elif any(not isinstance(request_form_generation.get(field), str) or not request_form_generation[field].strip() for field in required_form_fields):
                            errors.append("{} request_form_generation fields are incomplete".format(project["name"]))
                    if not isinstance(change_tracking, dict) or change_tracking.get("required") is not True:
                        errors.append("{} change_tracking.required must be true".format(project["name"]))
                    elif not isinstance(change_tracking.get("document_path"), str) or not change_tracking["document_path"].strip():
                        errors.append("{} change_tracking.document_path is required".format(project["name"]))
                    elif "central_changelog" in change_tracking and change_tracking["central_changelog"] is not None and not isinstance(change_tracking["central_changelog"], str):
                        errors.append("{} change_tracking.central_changelog must be a string or null".format(project["name"]))
                    if any(risk not in policy for risk in MANIFEST["risk_levels"]):
                        errors.append("{} approval policy must define R0-R3".format(project["name"]))
                    for risk in ("R2", "R3"):
                        if policy.get(risk) == "auto":
                            errors.append("{} approval policy cannot auto-approve {}".format(project["name"], risk))
                    checked.append(project["detail"])
            checked.append("config/projects/index.json")
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            errors.append("invalid structured project configuration: " + str(exc))
    result = {"ok": not errors, "errors": errors, "warnings": warnings, "checked": checked}
    return result


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", default=str(ROOT))
    sub = parser.add_subparsers(dest="command", required=True)
    submission = sub.add_parser("submission-check")
    submission.add_argument("--project", required=True)
    submission.add_argument("--repo", required=True)
    selection = submission.add_mutually_exclusive_group(required=True)
    selection.add_argument("--staged", action="store_true")
    selection.add_argument("--base")
    submission.add_argument("--head", default="HEAD")
    validate = sub.add_parser("validate-id")
    validate.add_argument("task_id")
    show = sub.add_parser("context")
    show.add_argument("task_id")
    show.add_argument("--project", help="精确选择项目；默认选择最早可执行项目")
    score_check = sub.add_parser("efficiency-check")
    score_check.add_argument("task_id")
    rework_check = sub.add_parser("rework-check")
    rework_check.add_argument("task_id")
    rework = sub.add_parser("rework-record")
    rework.add_argument("task_id")
    rework.add_argument("--event-id", required=True)
    rework.add_argument("--type", required=True, choices=MANIFEST["metrics"]["rework_types"])
    rework.add_argument("--loop", required=True, choices=("L1", "L2", "L3", "NONE"))
    rework.add_argument("--project", required=True)
    rework.add_argument("--from-stage", required=True, choices=STAGES)
    rework.add_argument("--to-stage", required=True, choices=STAGES)
    rework.add_argument("--occurred-at", required=True, help="带时区事件时间，未知用 NOT_AVAILABLE")
    rework.add_argument("--reason", required=True)
    rework.add_argument("--acceptance", required=True)
    rework.add_argument("--evidence", required=True)
    for command in ("delivery-check", "delivery-record"):
        delivery = sub.add_parser(command)
        delivery.add_argument("task_id")
    metric_start = sub.add_parser("metrics-start")
    metric_start.add_argument("task_id")
    metric_start.add_argument("--project", help="项目计时归属；须与 context 的目标一致")
    metric_start.add_argument("--stage", choices=STAGES)
    metric_start.add_argument("--started-at", help="阶段开始时记录的带时区 ISO 时间")
    metric = sub.add_parser("metrics-record")
    metric.add_argument("task_id")
    metric.add_argument("--project", help="关闭该项目的计时；并行项目必须明确指定")
    metric.add_argument("--stage", choices=STAGES)
    metric.add_argument("--outcome", required=True, choices=METRIC_OUTCOMES)
    metric.add_argument("--input-tokens", type=int)
    metric.add_argument("--cached-input-tokens", type=int)
    metric.add_argument("--output-tokens", type=int)
    metric.add_argument("--reasoning-tokens", type=int)
    metric.add_argument("--total-tokens", type=int)
    metric.add_argument("--token-source")
    metric.add_argument("--codex-session-id", action="append", help="覆盖或补充自动采集的 Codex session UUID")
    metric.add_argument("--codex-home", help="Codex 数据目录，默认使用 CODEX_HOME 或当前用户 .codex")
    metric.add_argument("--antigravity-conversation-id", action="append", help="覆盖或补充自动采集的 Antigravity conversation UUID")
    metric.add_argument("--antigravity-dir", help="Antigravity 数据目录，默认使用 ANTIGRAVITY_APP_DATA_DIR 或 ~/.gemini/antigravity")
    metric.add_argument("--claude-session-id", action="append", help="显式指定 Claude Code session UUID，可重复")
    metric.add_argument("--claude-session-file", action="append", help="显式指定 Claude Code session JSONL，可重复")
    metric.add_argument("--claude-dir", help="Claude Code 数据目录，默认使用 CLAUDE_CONFIG_DIR 或 ~/.claude")
    metric.add_argument("--omp-session-file", action="append", help="显式指定 OMP 主 session JSONL，可重复")
    metric.add_argument("--omp-agent-dir", help="OMP agent 数据目录，默认使用 PI_CODING_AGENT_DIR 或当前用户 .omp/agent")
    metric.add_argument("--no-auto-tokens", action="store_true", help="禁用本次 session Token 自动采集")
    metric.add_argument("--rework-count", type=int, default=0, help="旧记录兼容字段；新回流使用 rework-record")
    metric.add_argument("--accepted-units", type=int)
    metric.add_argument("--rework-units", type=int)
    metric.add_argument("--note")
    metric.add_argument("--waiting-seconds", type=int, help="已知等待秒数，不得超过本轮墙钟用时")
    backfill = sub.add_parser("metrics-backfill")
    backfill.add_argument("task_id")
    backfill.add_argument("--stage", action="append", choices=STAGES, help="只回填指定阶段，可重复")
    backfill.add_argument("--codex-session-id", action="append", help="提供历史阶段对应的 Codex session UUID，可重复")
    backfill.add_argument("--codex-home", help="Codex 数据目录，默认使用 CODEX_HOME 或当前用户 .codex")
    backfill.add_argument("--antigravity-conversation-id", action="append", help="提供历史阶段对应的 Antigravity conversation UUID，可重复")
    backfill.add_argument("--antigravity-dir", help="Antigravity 数据目录，默认使用 ANTIGRAVITY_APP_DATA_DIR 或 ~/.gemini/antigravity")
    backfill.add_argument("--claude-session-id", action="append", help="提供历史阶段对应的 Claude Code session UUID，可重复")
    backfill.add_argument("--claude-session-file", action="append", help="提供历史阶段对应的 Claude Code session JSONL，可重复")
    backfill.add_argument("--claude-dir", help="Claude Code 数据目录，默认使用 CLAUDE_CONFIG_DIR 或 ~/.claude")
    backfill.add_argument("--omp-session-file", action="append", help="提供历史阶段对应的 OMP 主 session JSONL，可重复")
    backfill.add_argument("--omp-agent-dir", help="OMP agent 数据目录，默认使用 PI_CODING_AGENT_DIR 或当前用户 .omp/agent")
    backfill.add_argument("--dry-run", action="store_true")
    backfill.add_argument("--force", action="store_true", help="覆盖已有精确 Token 值")
    summary_cmd = sub.add_parser("metrics-summary", help="输出阶段耗时、S4 阻塞率、返工类型与多端精确 Token 覆盖的核心观测摘要")
    summary_cmd.add_argument("task_id", nargs="?", help="指定单个需求 id；省略或配合 --all 汇总整个工作区")
    summary_cmd.add_argument("--all", action="store_true", help="汇总整个工作区所有需求")
    sync_cmd = sub.add_parser("sync-merged", help="扫描已合入目标主干但未归档的需求，支持一键归档与安全清理干净 worktree")
    sync_cmd.add_argument("--task", action="append", help="仅检查指定需求 id，可重复")
    sync_cmd.add_argument("--apply", action="store_true", help="执行归档写入 state.md（默认只读 dry-run）")
    sync_cmd.add_argument("--clean-worktrees", action="store_true", help="配合 --apply 非强制移除干净且确认归属的工作流 worktree")
    sync_cmd.add_argument("--fetch", action="store_true", help="检查前对涉及仓库执行一次 git fetch origin --prune")
    ft_cmd = sub.add_parser("fast-track", help="轻轨模式（只读排查 / <=10 行热修 / 一次性脚本单文件闭环）")
    ft_sub = ft_cmd.add_subparsers(dest="ft_action", required=True)
    ft_start = ft_sub.add_parser("start")
    ft_start.add_argument("task_id")
    ft_start.add_argument("--kind", required=True, choices=("readonly", "hotfix", "ops_script"))
    ft_start.add_argument("--summary", required=True)
    ft_start.add_argument("--project")
    ft_start.add_argument("--started-at")
    ft_close = ft_sub.add_parser("close")
    ft_close.add_argument("task_id")
    ft_close.add_argument("--outcome", required=True, choices=("PASS", "BLOCKED", "CANCELLED", "ESCALATED"))
    ft_close.add_argument("--summary", required=True)
    ft_close.add_argument("--verification", required=True)
    ft_close.add_argument("--changed-lines", type=int)
    ft_close.add_argument("--note")
    ft_close.add_argument("--no-auto-tokens", action="store_true")
    ft_close.add_argument("--codex-session-id", action="append")
    ft_close.add_argument("--codex-home")
    ft_close.add_argument("--antigravity-conversation-id", action="append")
    ft_close.add_argument("--antigravity-dir")
    ft_close.add_argument("--claude-session-id", action="append")
    ft_close.add_argument("--claude-session-file", action="append")
    ft_close.add_argument("--claude-dir")
    ft_close.add_argument("--omp-session-file", action="append")
    ft_close.add_argument("--omp-agent-dir")
    ft_esc = ft_sub.add_parser("escalate")
    ft_esc.add_argument("task_id")
    ft_esc.add_argument("--reason")
    transition = sub.add_parser("can-transition")
    transition.add_argument("current", choices=STAGES)
    transition.add_argument("target", choices=STAGES)
    sub.add_parser("doctor")
    args = parser.parse_args(argv)
    root = Path(args.workspace).resolve()
    try:
        if args.command == "submission-check":
            payload = check_submission(root, args.project, Path(args.repo).resolve(), args.staged, args.base, args.head)
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0 if payload["ok"] else 2
        if args.command == "validate-id":
            valid, reason = validate_task_id(args.task_id)
            payload = {"ok": valid, "task_id": args.task_id, "error": reason or None}
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0 if valid else 2
        if args.command == "context":
            payload = context(args.task_id, root, args.project)
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        if args.command == "efficiency-check":
            valid, reason = validate_task_id(args.task_id)
            if not valid:
                raise ValueError(reason)
            payload = efficiency_status(args.task_id, root)
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0 if payload["status"] == "SCORED" else 2
        if args.command == "rework-check":
            payload = check_rework(args.task_id, root)
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 2 if payload["status"] == "INVALID" else 0
        if args.command == "rework-record":
            valid, reason = validate_task_id(args.task_id)
            if not valid:
                raise ValueError(reason)
            state = state_for(args.task_id, root)
            selected_project = _markdown_value(args.project)
            if selected_project not in {_project_name(row) for row in state.get("projects", [])}:
                raise ValueError("project is not declared in this task: " + selected_project)
            payload = record_rework(args.task_id, root, {
                "id": args.event_id, "type": args.type, "loop": args.loop, "project": selected_project,
                "from_stage": args.from_stage, "to_stage": args.to_stage, "occurred_at": args.occurred_at,
                "reason": args.reason, "acceptance": args.acceptance, "evidence": args.evidence,
            })
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        if args.command in ("delivery-check", "delivery-record"):
            valid, reason = validate_task_id(args.task_id)
            if not valid:
                raise ValueError(reason)
            state = state_for(args.task_id, root)
            action = record_delivery if args.command == "delivery-record" else check_delivery
            payload = action(args.task_id, root, state)
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0 if payload["status"] == "CURRENT" else 2
        if args.command == "metrics-start":
            result = start_stage_metrics(args.task_id, root, args.stage, args.started_at, args.project)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "metrics-record":
            result = record_stage_metrics(
                args.task_id,
                root,
                args.stage,
                args.outcome,
                args.input_tokens,
                args.cached_input_tokens,
                args.output_tokens,
                args.reasoning_tokens,
                args.total_tokens,
                args.token_source,
                args.rework_count,
                args.accepted_units,
                args.rework_units,
                args.note,
                not args.no_auto_tokens,
                args.codex_session_id,
                Path(args.codex_home).resolve() if args.codex_home else None,
                args.omp_session_file,
                Path(args.omp_agent_dir).resolve() if args.omp_agent_dir else None,
                args.project,
                args.waiting_seconds,
                antigravity_conversation_ids=args.antigravity_conversation_id,
                antigravity_dir=Path(args.antigravity_dir).resolve() if args.antigravity_dir else None,
                claude_session_ids=args.claude_session_id,
                claude_session_files=args.claude_session_file,
                claude_dir=Path(args.claude_dir).resolve() if args.claude_dir else None,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "metrics-backfill":
            result = backfill_stage_metrics(
                args.task_id,
                root,
                args.stage,
                args.codex_session_id,
                Path(args.codex_home).resolve() if args.codex_home else None,
                dry_run=args.dry_run,
                force=args.force,
                omp_session_files=args.omp_session_file,
                omp_agent_dir=Path(args.omp_agent_dir).resolve() if args.omp_agent_dir else None,
                antigravity_conversation_ids=args.antigravity_conversation_id,
                antigravity_dir=Path(args.antigravity_dir).resolve() if args.antigravity_dir else None,
                claude_session_ids=args.claude_session_id,
                claude_session_files=args.claude_session_file,
                claude_dir=Path(args.claude_dir).resolve() if args.claude_dir else None,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "metrics-summary":
            target_id = None if args.all else args.task_id
            result = summarize_metrics(root, target_id)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "sync-merged":
            result = sync_merged(
                root,
                task_ids=args.task,
                apply=args.apply,
                clean_worktrees=args.clean_worktrees,
                fetch=args.fetch,
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "fast-track":
            if args.ft_action == "start":
                result = start_fast_track(
                    args.task_id,
                    root,
                    kind=args.kind,
                    summary=args.summary,
                    project=args.project,
                    started_at=args.started_at,
                )
            elif args.ft_action == "close":
                result = close_fast_track(
                    args.task_id,
                    root,
                    outcome=args.outcome,
                    verification=args.verification,
                    summary=args.summary,
                    changed_lines=args.changed_lines,
                    note=args.note,
                    auto_tokens=not args.no_auto_tokens,
                    codex_session_ids=args.codex_session_id,
                    codex_home=Path(args.codex_home).resolve() if args.codex_home else None,
                    antigravity_conversation_ids=args.antigravity_conversation_id,
                    antigravity_dir=Path(args.antigravity_dir).resolve() if args.antigravity_dir else None,
                    claude_session_ids=args.claude_session_id,
                    claude_session_files=args.claude_session_file,
                    claude_dir=Path(args.claude_dir).resolve() if args.claude_dir else None,
                    omp_session_files=args.omp_session_file,
                    omp_agent_dir=Path(args.omp_agent_dir).resolve() if args.omp_agent_dir else None,
                )
            else:
                result = escalate_fast_track(args.task_id, root, reason=args.reason)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "can-transition":
            allowed = can_transition(args.current, args.target)
            print(json.dumps({"ok": allowed, "current": args.current, "target": args.target}, ensure_ascii=False, indent=2))
            return 0 if allowed else 3
        result = doctor(root)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["ok"] else 1
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
