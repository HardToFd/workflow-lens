"""Fast-Track lightweight single-file workflow for small, low-risk tasks.

Applicable ONLY to:
- readonly: read-only investigation, log/data audit (0 code changes)
- hotfix: single-repo reversible local fix (<= 10 substantive changed lines, R0/R1)
- ops_script: one-off local analysis/ops script (not entering business repo master)

Any task crossing >=2 repos, >10 changed lines, public API/schema/security (R2/R3),
or dual-baseline integration must escalate to standard S1-S6 via `fast-track escalate`.
"""

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from .core import MANIFEST, validate_task_id
    from .metrics_store import metrics_lock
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
    from core import MANIFEST, validate_task_id
    from metrics_store import metrics_lock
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


TZ_CN = timezone(timedelta(hours=8))
FAST_TRACK_KINDS = ("readonly", "hotfix", "ops_script")
FAST_TRACK_OUTCOMES = ("PASS", "BLOCKED", "CANCELLED", "ESCALATED")
MAX_HOTFIX_LINES = 10


def _now_iso() -> str:
    return datetime.now(TZ_CN).replace(microsecond=0).isoformat()


def _parse_ts(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    return parsed


def _normalize_ts(value: str) -> str:
    return _parse_ts(value).astimezone(TZ_CN).replace(microsecond=0).isoformat()


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


def _merge_unique(*groups: Optional[List[str]]) -> List[str]:
    result = []
    for group in groups:
        for item in group or []:
            if item and item not in result:
                result.append(item)
    return result


def _clean_line(value: Optional[str], default: str = "无") -> str:
    text = (value or "").replace("\r", " ").replace("\n", " ").strip()
    return text or default


def fast_track_doc_path(root: Path, task_id: str) -> Path:
    return root / "work" / task_id / "fast-track.md"


def fast_track_marker_path(root: Path, task_id: str) -> Path:
    return root / "work" / task_id / "scratch" / "metrics" / "FT-active.json"


def read_fast_track(path: Path) -> Dict[str, Any]:
    content = path.read_text(encoding="utf-8")
    fields = {}  # type: Dict[str, str]
    for raw in content.splitlines():
        if raw.startswith("## "):
            break
        m = re.match(r"^- ([^:：]+)[：:]\s*(.*)$", raw)
        if m:
            val = m.group(2).strip().strip("`").strip()
            fields[m.group(1).strip()] = val
    return {
        "mode": "fast-track",
        "kind": fields.get("类型", ""),
        "status": fields.get("状态", "ACTIVE"),
        "project": fields.get("项目", "无"),
        "summary": fields.get("目标", ""),
        "started_at": fields.get("开始时间", ""),
        "ended_at": fields.get("结束时间", ""),
        "outcome": fields.get("结果", ""),
    }


def _collect_current_sessions(task_id: str, subcommand: str) -> Dict[str, List[str]]:
    codex = current_codex_session_ids()
    ag = [] if codex else current_antigravity_conversation_ids()
    claude_ids = [] if (codex or ag) else current_claude_session_ids()
    claude_files = [] if (codex or ag or claude_ids) else current_claude_session_files()
    omp = [] if (codex or ag or claude_ids or claude_files) else current_omp_session_files(
        command_hints=[subcommand, task_id]
    )
    return {
        "codex_session_ids": codex,
        "antigravity_conversation_ids": ag,
        "claude_session_ids": claude_ids,
        "claude_session_files": claude_files,
        "omp_session_files": omp,
    }


def start_fast_track(
    task_id: str,
    root: Path,
    kind: str,
    summary: str,
    project: Optional[str] = None,
    started_at: Optional[str] = None,
) -> Dict[str, Any]:
    valid, reason = validate_task_id(task_id)
    if not valid:
        raise ValueError(reason)
    if kind not in FAST_TRACK_KINDS:
        raise ValueError("kind must be one of " + ", ".join(FAST_TRACK_KINDS))
    clean_summary = _clean_line(summary, "")
    if not clean_summary:
        raise ValueError("summary is required")

    task_dir = root / "work" / task_id
    if (task_dir / "state.md").is_file() or (task_dir / "state.json").is_file():
        raise ValueError("task already uses standard S1-S6 state; cannot start as fast-track")

    doc = fast_track_doc_path(root, task_id)
    marker = fast_track_marker_path(root, task_id)
    now = _normalize_ts(started_at) if started_at else _now_iso()
    sessions = _collect_current_sessions(task_id, "fast-track")

    with metrics_lock(task_dir):
        if marker.is_file() and doc.is_file():
            active = json.loads(marker.read_text(encoding="utf-8"))
            changed = False
            for key, values in sessions.items():
                merged = _merge_unique(active.get(key), values)
                if merged != active.get(key, []):
                    active[key] = merged
                    changed = True
            if changed:
                _atomic_write_text(marker, json.dumps(active, ensure_ascii=False, indent=2) + "\n")
            return {
                "ok": True,
                "status": "ALREADY_RUNNING",
                "mode": "fast-track",
                "task_id": task_id,
                "kind": active.get("kind"),
                "project": active.get("project"),
                "started_at": active.get("started_at"),
                "document": str(doc.relative_to(root)).replace("\\", "/"),
            }
        if doc.is_file():
            existing = read_fast_track(doc)
            if existing["status"] in ("CLOSED", "ESCALATED"):
                raise ValueError("fast-track task is already " + existing["status"])

        active = {
            "schema_version": 1,
            "mode": "fast-track",
            "kind": kind,
            "project": project or None,
            "started_at": now,
        }
        active.update(sessions)
        _atomic_write_text(marker, json.dumps(active, ensure_ascii=False, indent=2) + "\n")

        content = (
            "# Fast-Track 轻轨记录：{task_id}\n\n"
            "- 模式: `fast-track`\n"
            "- 类型: `{kind}`\n"
            "- 状态: `ACTIVE`\n"
            "- 项目: `{project}`\n"
            "- 目标: {summary}\n"
            "- 开始时间: `{started_at}`\n\n"
            "## 执行与验证\n\n"
            "- 变更摘要: 待补充\n"
            "- 实质变更行数: `NOT_AVAILABLE`\n"
            "- 验证证据: 待执行（禁止将 `NOT_RUN` 写为 `PASS`）\n\n"
            "## 收口度量\n\n"
            "- 结果: `ACTIVE`\n"
            "- 结束时间: `NOT_AVAILABLE`\n"
            "- 用时: `NOT_AVAILABLE`\n"
            "- Token 来源: `NOT_AVAILABLE`\n"
            "- Token: `NOT_AVAILABLE`\n"
            "- 备注: 无\n"
        ).format(
            task_id=task_id,
            kind=kind,
            project=project or "无",
            summary=clean_summary,
            started_at=now,
        )
        _atomic_write_text(doc, content)

    return {
        "ok": True,
        "status": "STARTED",
        "mode": "fast-track",
        "task_id": task_id,
        "kind": kind,
        "project": project,
        "started_at": now,
        "document": str(doc.relative_to(root)).replace("\\", "/"),
        "reference": "workflow/references/fast-track.md",
    }


def _token_text(values: Dict[str, Optional[int]]) -> str:
    keys = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens", "total_tokens")
    if not any(values.get(k) is not None for k in keys):
        return "NOT_AVAILABLE"
    return (
        "input={input_tokens}, cached_input={cached_input_tokens}, output={output_tokens}, "
        "reasoning={reasoning_tokens}, total={total_tokens}"
    ).format(**{k: ("NOT_AVAILABLE" if values.get(k) is None else values[k]) for k in keys})


def close_fast_track(
    task_id: str,
    root: Path,
    outcome: str,
    verification: str,
    summary: str,
    changed_lines: Optional[int] = None,
    note: Optional[str] = None,
    auto_tokens: bool = True,
    codex_session_ids: Optional[List[str]] = None,
    codex_home: Optional[Path] = None,
    antigravity_conversation_ids: Optional[List[str]] = None,
    antigravity_dir: Optional[Path] = None,
    claude_session_ids: Optional[List[str]] = None,
    claude_session_files: Optional[List[str]] = None,
    claude_dir: Optional[Path] = None,
    omp_session_files: Optional[List[str]] = None,
    omp_agent_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    valid, reason = validate_task_id(task_id)
    if not valid:
        raise ValueError(reason)
    if outcome not in FAST_TRACK_OUTCOMES:
        raise ValueError("outcome must be one of " + ", ".join(FAST_TRACK_OUTCOMES))
    if changed_lines is not None and changed_lines < 0:
        raise ValueError("changed_lines must be non-negative")
    clean_verification = _clean_line(verification, "")
    clean_summary = _clean_line(summary, "")
    if not clean_verification:
        raise ValueError("verification evidence is required (write explicit NOT_RUN reason if not run)")
    if not clean_summary:
        raise ValueError("summary is required")

    doc = fast_track_doc_path(root, task_id)
    marker = fast_track_marker_path(root, task_id)
    if not doc.is_file():
        raise ValueError("fast-track document does not exist; run fast-track start first")

    meta = read_fast_track(doc)
    kind = meta["kind"]
    max_lines = (MANIFEST.get("fast_track") or {}).get("max_hotfix_changed_lines", MAX_HOTFIX_LINES)
    if kind == "hotfix" and changed_lines is not None and changed_lines > max_lines and outcome == "PASS":
        raise ValueError(
            "hotfix changed_lines ({}) exceeds fast-track limit ({}); run `fast-track escalate {}` to promote to S1-S6".format(
                changed_lines, max_lines, task_id
            )
        )
    if kind == "readonly" and changed_lines is not None and changed_lines > 0 and outcome == "PASS":
        raise ValueError("readonly fast-track cannot have code changes; escalate or use hotfix")

    active = json.loads(marker.read_text(encoding="utf-8")) if marker.is_file() else {}
    started_at = active.get("started_at") or meta.get("started_at") or _now_iso()
    ended_at = _now_iso()
    elapsed_seconds = max(0, int((_parse_ts(ended_at) - _parse_ts(started_at)).total_seconds()))

    tokens = {
        "input_tokens": None,
        "cached_input_tokens": None,
        "output_tokens": None,
        "reasoning_tokens": None,
        "total_tokens": None,
    }  # type: Dict[str, Optional[int]]
    token_source = "NOT_AVAILABLE"
    if auto_tokens:
        explicit_any = any([codex_session_ids, antigravity_conversation_ids, claude_session_ids, claude_session_files, omp_session_files])
        sel_codex = _merge_unique(codex_session_ids) if explicit_any else _merge_unique(active.get("codex_session_ids"), current_codex_session_ids())
        sel_ag = _merge_unique(antigravity_conversation_ids) if explicit_any else _merge_unique(active.get("antigravity_conversation_ids"), [] if sel_codex else current_antigravity_conversation_ids())
        sel_claude_ids = _merge_unique(claude_session_ids) if explicit_any else _merge_unique(active.get("claude_session_ids"), [] if (sel_codex or sel_ag) else current_claude_session_ids())
        sel_claude_files = _merge_unique(claude_session_files) if explicit_any else _merge_unique(active.get("claude_session_files"), [] if (sel_codex or sel_ag or sel_claude_ids) else current_claude_session_files())
        sel_omp = _merge_unique(omp_session_files) if explicit_any else _merge_unique(active.get("omp_session_files"), [] if (sel_codex or sel_ag or sel_claude_ids or sel_claude_files) else current_omp_session_files(omp_agent_dir=omp_agent_dir, command_hints=["fast-track", task_id]))
        collected = collect_runtime_usage(
            started_at,
            ended_at,
            codex_session_ids=sel_codex or None,
            codex_home=codex_home or default_codex_home(),
            omp_session_files=sel_omp or None,
            omp_agent_dir=omp_agent_dir,
            antigravity_conversation_ids=sel_ag or None,
            antigravity_dir=antigravity_dir or default_antigravity_dir(),
            claude_session_ids=sel_claude_ids or None,
            claude_session_files=sel_claude_files or None,
            claude_dir=claude_dir or default_claude_dir(),
        )
        if collected.get("available"):
            for k in tokens:
                tokens[k] = collected[k]
            token_source = str(collected["source"]).replace("`", "'")
        else:
            token_source = "NOT_AVAILABLE: " + str(collected.get("reason") or "unknown reason").replace("`", "'")

    final_status = "ESCALATED" if outcome == "ESCALATED" else "CLOSED"
    content = (
        "# Fast-Track 轻轨记录：{task_id}\n\n"
        "- 模式: `fast-track`\n"
        "- 类型: `{kind}`\n"
        "- 状态: `{status}`\n"
        "- 项目: `{project}`\n"
        "- 目标: {goal}\n"
        "- 开始时间: `{started_at}`\n\n"
        "## 执行与验证\n\n"
        "- 变更摘要: {summary}\n"
        "- 实质变更行数: `{changed_lines}`\n"
        "- 验证证据: {verification}\n\n"
        "## 收口度量\n\n"
        "- 结果: `{outcome}`\n"
        "- 结束时间: `{ended_at}`\n"
        "- 用时: `{elapsed_seconds}` 秒\n"
        "- Token 来源: `{token_source}`\n"
        "- Token: `{token_text}`\n"
        "- 备注: {note}\n"
    ).format(
        task_id=task_id,
        kind=kind,
        status=final_status,
        project=meta.get("project") or "无",
        goal=meta.get("summary") or clean_summary,
        started_at=started_at,
        summary=clean_summary,
        changed_lines="NOT_AVAILABLE" if changed_lines is None else changed_lines,
        verification=clean_verification,
        outcome=outcome,
        ended_at=ended_at,
        elapsed_seconds=elapsed_seconds,
        token_source=token_source,
        token_text=_token_text(tokens),
        note=_clean_line(note),
    )

    with metrics_lock(root / "work" / task_id):
        _atomic_write_text(doc, content)
        if marker.is_file():
            marker.unlink()

    return {
        "ok": True,
        "mode": "fast-track",
        "task_id": task_id,
        "status": final_status,
        "outcome": outcome,
        "elapsed_seconds": elapsed_seconds,
        "token_source": token_source,
        "tokens": tokens,
        "document": str(doc.relative_to(root)).replace("\\", "/"),
    }


def escalate_fast_track(task_id: str, root: Path, reason: Optional[str] = None) -> Dict[str, Any]:
    valid, err = validate_task_id(task_id)
    if not valid:
        raise ValueError(err)
    doc = fast_track_doc_path(root, task_id)
    if not doc.is_file():
        raise ValueError("fast-track document does not exist: " + str(doc))
    meta = read_fast_track(doc)
    clean_reason = _clean_line(reason, "超出轻轨边界，升级至标准 S1-S6")
    now = _now_iso()

    # Close fast-track record as ESCALATED
    close_fast_track(
        task_id=task_id,
        root=root,
        outcome="ESCALATED",
        verification="已升级至标准 S1-S6 流程执行验证",
        summary=meta.get("summary") or clean_reason,
        note=clean_reason,
        auto_tokens=True,
    )

    prd_path = root / "prds" / (task_id + ".md")
    created_prd = False
    if not prd_path.is_file():
        prd_content = (
            "# {task_id}\n\n"
            "> 由 Fast-Track 轻轨任务升级而来（原记录：`work/{task_id}/fast-track.md`）。\n\n"
            "## 背景与目标\n\n"
            "- 原轻轨目标：{summary}\n"
            "- 升级原因：{reason}\n"
            "- 原关联项目：{project}\n\n"
            "## 验收标准\n\n"
            "- [ ] 待在 S1 阶段结合代码与上下文细化验收标准\n"
        ).format(
            task_id=task_id,
            summary=meta.get("summary") or "见 fast-track.md",
            reason=clean_reason,
            project=meta.get("project") or "待确认",
        )
        _atomic_write_text(prd_path, prd_content)
        created_prd = True

    state_path = root / "work" / task_id / "state.md"
    created_state = False
    if not state_path.is_file():
        state_content = (
            "# {task_id} 状态\n\n"
            "- 环节: S1\n"
            "- 状态: 进行中（由 Fast-Track 升级：{reason}）\n"
            "- 闸口A: 待定\n"
            "- 闸口B: 待定\n"
            "- 更新时间: {now}\n"
        ).format(task_id=task_id, reason=clean_reason, now=now)
        _atomic_write_text(state_path, state_content)
        created_state = True

    return {
        "ok": True,
        "task_id": task_id,
        "status": "ESCALATED_TO_S1",
        "reason": clean_reason,
        "prd_path": str(prd_path.relative_to(root)).replace("\\", "/"),
        "state_path": str(state_path.relative_to(root)).replace("\\", "/"),
        "created_prd": created_prd,
        "created_state": created_state,
    }
