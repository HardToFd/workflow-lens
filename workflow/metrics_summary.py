"""Aggregate the three core automatic workflow observation signals.

Core signals (zero manual audit required):
1. Stage duration & attempt counts
2. S4 block rate
3. Unique rework event distribution by type
Plus honest multi-runtime exact token coverage (never substituting 0 for missing).
"""

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from .core import MANIFEST, STAGES, validate_task_id
    from .rework import read_rework
except ImportError:
    from core import MANIFEST, STAGES, validate_task_id
    from rework import read_rework


STAGE_SECTION_RE = re.compile(
    r"(?ms)^## (?P<stage>S[1-6]) · 尝试 (?P<attempt>\d+)\n(?P<body>.*?)(?=^## |\Z)"
)
OUTCOME_RE = re.compile(r"(?m)^- 结果[：:][ \t]*`?([A-Z_]+)`?[ \t]*$")
ELAPSED_RE = re.compile(r"(?m)^- 用时[：:][ \t]*`?(\d+)`?[ \t]*秒?[ \t]*$")
TOKEN_SOURCE_RE = re.compile(r"(?m)^- Token 来源[：:][ \t]*`([^`]*)`[ \t]*$")
TOKEN_TOTAL_RE = re.compile(r"(?m)^- Token[：:][ \t]*`([^`]*)`[ \t]*$")
TOTAL_VALUE_RE = re.compile(r"\btotal=(\d+)\b")


def _classify_runtime(source: str) -> str:
    lowered = (source or "").lower()
    if "codex" in lowered:
        return "codex"
    if "antigravity" in lowered:
        return "antigravity"
    if "claude" in lowered:
        return "claude_code"
    if "omp" in lowered:
        return "omp"
    return "other"


def _parse_task_metrics(content: str) -> Dict[str, Any]:
    by_stage = {
        stage: {"attempts": 0, "elapsed_seconds": 0, "blocked": 0, "failed": 0, "passed": 0}
        for stage in STAGES
    }
    total_attempts = 0
    total_elapsed = 0
    token_covered = 0
    token_missing = 0
    token_total = 0
    by_runtime = {
        "codex": {"attempts": 0, "total_tokens": 0},
        "antigravity": {"attempts": 0, "total_tokens": 0},
        "claude_code": {"attempts": 0, "total_tokens": 0},
        "omp": {"attempts": 0, "total_tokens": 0},
        "other": {"attempts": 0, "total_tokens": 0},
    }

    for match in STAGE_SECTION_RE.finditer(content):
        stage = match.group("stage")
        body = match.group("body")
        total_attempts += 1
        bucket = by_stage[stage]
        bucket["attempts"] += 1

        outcome_match = OUTCOME_RE.search(body)
        outcome = outcome_match.group(1) if outcome_match else ""
        if outcome == "BLOCKED":
            bucket["blocked"] += 1
        elif outcome == "FAIL":
            bucket["failed"] += 1
        elif outcome == "PASS":
            bucket["passed"] += 1

        elapsed_match = ELAPSED_RE.search(body)
        if elapsed_match:
            sec = int(elapsed_match.group(1))
            bucket["elapsed_seconds"] += sec
            total_elapsed += sec

        tok_match = TOKEN_TOTAL_RE.search(body)
        tok_text = tok_match.group(1).strip() if tok_match else "NOT_AVAILABLE"
        total_match = TOTAL_VALUE_RE.search(tok_text) if tok_text != "NOT_AVAILABLE" else None
        if total_match:
            amount = int(total_match.group(1))
            token_covered += 1
            token_total += amount
            src_match = TOKEN_SOURCE_RE.search(body)
            runtime = _classify_runtime(src_match.group(1) if src_match else "")
            by_runtime[runtime]["attempts"] += 1
            by_runtime[runtime]["total_tokens"] += amount
        else:
            token_missing += 1

    rework = read_rework(content)
    rework_by_type = {kind: 0 for kind in MANIFEST["metrics"]["rework_types"]}
    for event in rework["events"]:
        kind = event["type"]
        if kind in rework_by_type:
            rework_by_type[kind] += 1

    s4 = by_stage["S4"]
    s4_block_rate = round(s4["blocked"] / s4["attempts"], 4) if s4["attempts"] else None
    rework_total = rework["event_count"]
    scope_ratio = round(rework_by_type.get("scope_change", 0) / rework_total, 4) if rework_total else None
    token_coverage = round(token_covered / total_attempts, 4) if total_attempts else None

    return {
        "attempts": total_attempts,
        "elapsed_seconds": total_elapsed,
        "by_stage": by_stage,
        "s4_block_rate": {
            "attempts": s4["attempts"],
            "blocked": s4["blocked"],
            "rate": s4_block_rate,
        },
        "rework": {
            "status": rework["status"],
            "total_events": rework_total,
            "l1_defect_events": rework["l1_count"],
            "by_type": rework_by_type,
            "scope_change_ratio": scope_ratio,
            "issues": rework["issues"],
        },
        "tokens": {
            "covered_attempts": token_covered,
            "missing_attempts": token_missing,
            "coverage_rate": token_coverage,
            "exact_total_tokens": token_total if token_covered else None,
            "by_runtime": by_runtime,
        },
    }


def summarize_metrics(root: Path, task_id: Optional[str] = None) -> Dict[str, Any]:
    if task_id is not None:
        valid, reason = validate_task_id(task_id)
        if not valid:
            raise ValueError(reason)
        metrics_path = root / "work" / task_id / "metrics.md"
        content = metrics_path.read_text(encoding="utf-8") if metrics_path.is_file() else ""
        data = _parse_task_metrics(content)
        data.update(ok=True, scope="task", task_id=task_id, has_metrics=metrics_path.is_file())
        return data

    work_dir = root / "work"
    standard_tasks = 0
    tasks_with_metrics = 0
    fast_track_tasks = 0
    by_stage = {
        stage: {"attempts": 0, "elapsed_seconds": 0, "blocked": 0, "failed": 0, "passed": 0}
        for stage in STAGES
    }
    total_attempts = 0
    total_elapsed = 0
    token_covered = 0
    token_missing = 0
    token_total = 0
    by_runtime = {
        "codex": {"attempts": 0, "total_tokens": 0},
        "antigravity": {"attempts": 0, "total_tokens": 0},
        "claude_code": {"attempts": 0, "total_tokens": 0},
        "omp": {"attempts": 0, "total_tokens": 0},
        "other": {"attempts": 0, "total_tokens": 0},
    }
    rework_by_type = {kind: 0 for kind in MANIFEST["metrics"]["rework_types"]}
    rework_total = 0
    rework_l1 = 0
    rework_issues = []  # type: List[str]

    if work_dir.is_dir():
        for entry in sorted(work_dir.iterdir(), key=lambda p: p.name):
            if not entry.is_dir():
                continue
            has_ft = (entry / "fast-track.md").is_file()
            has_state = (entry / "state.md").is_file() or (entry / "state.json").is_file()
            metrics_path = entry / "metrics.md"
            if has_ft and not has_state:
                fast_track_tasks += 1
                continue
            standard_tasks += 1
            if not metrics_path.is_file():
                continue
            tasks_with_metrics += 1
            parsed = _parse_task_metrics(metrics_path.read_text(encoding="utf-8", errors="replace"))
            total_attempts += parsed["attempts"]
            total_elapsed += parsed["elapsed_seconds"]
            for stage in STAGES:
                for key in ("attempts", "elapsed_seconds", "blocked", "failed", "passed"):
                    by_stage[stage][key] += parsed["by_stage"][stage][key]
            tok = parsed["tokens"]
            token_covered += tok["covered_attempts"]
            token_missing += tok["missing_attempts"]
            if tok["exact_total_tokens"] is not None:
                token_total += tok["exact_total_tokens"]
            for rt, stats in tok["by_runtime"].items():
                by_runtime[rt]["attempts"] += stats["attempts"]
                by_runtime[rt]["total_tokens"] += stats["total_tokens"]
            rw = parsed["rework"]
            rework_total += rw["total_events"]
            rework_l1 += rw["l1_defect_events"]
            for kind, count in rw["by_type"].items():
                rework_by_type[kind] += count
            for issue in rw["issues"]:
                rework_issues.append("{}: {}".format(entry.name, issue))

    s4 = by_stage["S4"]
    return {
        "ok": True,
        "scope": "workspace",
        "standard_tasks": standard_tasks,
        "tasks_with_metrics": tasks_with_metrics,
        "fast_track_tasks": fast_track_tasks,
        "attempts": total_attempts,
        "elapsed_seconds": total_elapsed,
        "by_stage": by_stage,
        "s4_block_rate": {
            "attempts": s4["attempts"],
            "blocked": s4["blocked"],
            "rate": round(s4["blocked"] / s4["attempts"], 4) if s4["attempts"] else None,
        },
        "rework": {
            "total_events": rework_total,
            "l1_defect_events": rework_l1,
            "by_type": rework_by_type,
            "scope_change_ratio": round(rework_by_type.get("scope_change", 0) / rework_total, 4) if rework_total else None,
            "issues": rework_issues,
        },
        "tokens": {
            "covered_attempts": token_covered,
            "missing_attempts": token_missing,
            "coverage_rate": round(token_covered / total_attempts, 4) if total_attempts else None,
            "exact_total_tokens": token_total if token_covered else None,
            "by_runtime": by_runtime,
        },
    }
