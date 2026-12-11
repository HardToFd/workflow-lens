"""Read-only adapter to the dashboard's existing scoring engine."""

import json
import subprocess
from pathlib import Path

try:
    from .core import validate_task_id
    from .lifecycle import read_lifecycle
except ImportError:
    from core import validate_task_id
    from lifecycle import read_lifecycle


def check_efficiency(task_id, root, started_at, delivery=None):
    valid, reason = validate_task_id(task_id)
    if not valid:
        raise ValueError(reason)
    task = root / "work" / task_id
    metrics = task / "metrics.md"
    state = task / "state.md"
    payload = {
        "metrics": metrics.read_text(encoding="utf-8") if metrics.is_file() else "",
        "lifecycle": read_lifecycle(state.read_text(encoding="utf-8") if state.is_file() else ""),
        "delivery": delivery, "startedAt": started_at,
        "activeTimers": [p.name for p in (task / "scratch" / "metrics").glob("*-active.json")],
    }
    try:
        completed = subprocess.run(
            ["node", str(Path(__file__).with_name("efficiency_check.js"))],
            input=json.dumps(payload, ensure_ascii=False), capture_output=True,
            encoding="utf-8", timeout=15, check=True,
        )
        return json.loads(completed.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        # 度量已落盘后评分失败不能让调用方误以为记录丢失；首次实施由调用方拒绝放行。
        return {"status": "NOT_AVAILABLE", "score": None,
                "baseline": {"valid": False, "issues": ["评分检查不可用，请检查 Node.js 和评分器"]},
                "reasons": ["评分检查不可用，请检查 Node.js 和评分器"]}
