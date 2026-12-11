import json
import os
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from workflow.fast_track import close_fast_track, escalate_fast_track, start_fast_track
from workflow.lifecycle import read_lifecycle
from workflow.metrics_summary import summarize_metrics
from workflow.sync_merged import sync_merged
from workflow.token_usage import (
    collect_antigravity_usage,
    collect_claude_usage,
    collect_runtime_usage,
    discover_claude_session_files,
)
from workflow.workflowctl import (
    backfill_stage_metrics,
    context,
    doctor,
    record_stage_metrics,
    start_stage_metrics,
)


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo)] + list(args),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return res.stdout.strip()


def _init_repo_with_origin(root: Path, name: str = "demo-repo"):
    origin = root / (name + ".git")
    subprocess.run(["git", "init", "--bare", str(origin)], capture_output=True, check=True)
    repo = root / "projects" / name
    repo.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "master", str(repo)], capture_output=True, check=True)
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "remote", "add", "origin", str(origin))
    (repo / "app.txt").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "app.txt")
    _git(repo, "commit", "-m", "init")
    _git(repo, "push", "-u", "origin", "master")
    base_sha = _git(repo, "rev-parse", "HEAD")
    return repo, origin, base_sha


def _register_project(root: Path, name: str, rel_path: str, base_ref: str = "origin/master"):
    cfg_dir = root / "config" / "projects"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    index_path = cfg_dir / "index.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.is_file() else {"schema_version": 1, "projects": []}
    detail_rel = "config/projects/{}.json".format(name)
    index["projects"].append({"name": name, "detail": detail_rel})
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    detail = {
        "schema_version": 1,
        "name": name,
        "path": rel_path,
        "branch_model": {"base": base_ref, "feature": "feature/<id>", "delivery_target": "master"},
        "verification": ["git diff --check"],
        "change_tracking": {"required": True, "document_path": "docs/changes/<id>.md"},
        "approval_policy": {"R0": "auto", "R1": "gate_b", "R2": "gate_b", "R3": "gate_b"},
    }
    (root / detail_rel).write_text(json.dumps(detail, ensure_ascii=False, indent=2), encoding="utf-8")


class HighRoiUpgradesTests(unittest.TestCase):
    def test_antigravity_usage_collects_deduplicates_and_backfills(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ag_dir = root / "antigravity"
            cid = "33a66b39-12b1-4f6b-9f57-e8f6d043dccb"
            log = ag_dir / "brain" / cid / ".system_generated" / "logs" / "transcript.jsonl"
            log.parent.mkdir(parents=True)
            lines = [
                json.dumps({
                    "step_index": 1, "type": "PLANNER_RESPONSE", "status": "DONE",
                    "created_at": "2026-12-11T03:00:00Z", "input_tokens": 999, "cache_read_tokens": 100, "output_tokens": 50,
                }),
                json.dumps({
                    "step_index": 2, "type": "PLANNER_RESPONSE", "status": "DONE",
                    "created_at": "2026-12-11T03:01:00Z", "input_tokens": 200, "cache_read_tokens": 1000, "output_tokens": 40,
                }),
                # Re-emitted step_index 2 with higher/final output should deduplicate
                json.dumps({
                    "step_index": 2, "type": "PLANNER_RESPONSE", "status": "DONE",
                    "created_at": "2026-12-11T03:01:05Z", "input_tokens": 200, "cache_read_tokens": 1000, "output_tokens": 60,
                }),
                json.dumps({
                    "step_index": 3, "type": "CHECKPOINT", "status": "DONE",
                    "created_at": "2026-12-11T03:02:00Z", "input_tokens": 300, "cache_read_tokens": 2000, "output_tokens": 80,
                }),
                '{"step_index": 4, "type": "PLANNER_RESPONSE", "truncated',
            ]
            log.write_text("\n".join(lines) + "\n", encoding="utf-8")

            collected = collect_antigravity_usage(
                "2026-12-11T11:00:30+08:00",
                "2026-12-11T11:03:00+08:00",
                [cid],
                ag_dir,
            )
            self.assertTrue(collected["available"], collected)
            self.assertEqual(collected["runtime"], "antigravity")
            self.assertEqual(collected["event_count"], 2)
            # step 2: input=1200, cache=1000, out=60; step 3: input=2300, cache=2000, out=80
            self.assertEqual(collected["input_tokens"], 3500)
            self.assertEqual(collected["cached_input_tokens"], 3000)
            self.assertEqual(collected["output_tokens"], 140)
            self.assertEqual(collected["total_tokens"], 3640)

            metrics = root / "work" / "ag-demo" / "metrics.md"
            metrics.parent.mkdir(parents=True)
            metrics.write_text(
                "# metrics\n\n"
                "## S1 · 尝试 1\n\n"
                "- 结果：`PASS`\n"
                "- 开始：`2026-12-11T11:00:30+08:00`\n"
                "- 结束：`2026-12-11T11:03:00+08:00`\n"
                "- Token 来源：`NOT_AVAILABLE`\n"
                "- Token：`NOT_AVAILABLE`\n",
                encoding="utf-8",
            )
            res = backfill_stage_metrics(
                "ag-demo", root, ["S1"], None, None,
                antigravity_conversation_ids=[cid], antigravity_dir=ag_dir,
            )
            self.assertEqual(res["changed"], 1)
            self.assertIn("Antigravity transcript usage", metrics.read_text(encoding="utf-8"))
            self.assertIn("total=3640", metrics.read_text(encoding="utf-8"))

    def test_claude_code_usage_deduplicates_streaming_and_discovers_cwd(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            claude_dir = root / ".claude"
            proj = claude_dir / "projects" / "demo"
            proj.mkdir(parents=True)
            sid = "d19f7f02-68f9-45fb-a434-3ae56826ebe8"
            log = proj / (sid + ".jsonl")
            entries = [
                # Streaming chunk 1 & final chunk for same message.id
                {
                    "type": "assistant", "cwd": str(root), "timestamp": "2026-12-11T03:01:00Z",
                    "message": {
                        "id": "msg_001",
                        "usage": {"input_tokens": 10, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 500, "output_tokens": 5},
                    },
                },
                {
                    "type": "assistant", "cwd": str(root), "timestamp": "2026-12-11T03:01:02Z",
                    "message": {
                        "id": "msg_001",
                        "usage": {
                            "input_tokens": 10, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 500,
                            "output_tokens": 35, "output_tokens_details": {"thinking_tokens": 12},
                        },
                    },
                },
                {
                    "type": "assistant", "cwd": str(root), "timestamp": "2026-12-11T03:02:00Z",
                    "message": {
                        "id": "msg_002",
                        "usage": {"input_tokens": 20, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 600, "output_tokens": 15},
                    },
                },
            ]
            log.write_text("\n".join(json.dumps(e) for e in entries) + "\n", encoding="utf-8")

            disc = discover_claude_session_files({"CLAUDECODE": "1"}, cwd=root, claude_dir=claude_dir, now=time.time())
            self.assertTrue(disc["available"], disc)
            self.assertEqual(disc["files"], [str(log.resolve())])

            collected = collect_claude_usage(
                "2026-12-11T03:00:00Z",
                "2026-12-11T03:03:00Z",
                session_ids=[sid],
                claude_dir=claude_dir,
            )
            self.assertTrue(collected["available"], collected)
            self.assertEqual(collected["runtime"], "claude_code")
            self.assertEqual(collected["event_count"], 2)
            # msg_001: input=610, cache=500, out=35, reason=12; msg_002: input=620, cache=600, out=15
            self.assertEqual(collected["input_tokens"], 1230)
            self.assertEqual(collected["cached_input_tokens"], 1100)
            self.assertEqual(collected["output_tokens"], 50)
            self.assertEqual(collected["reasoning_tokens"], 12)
            self.assertEqual(collected["total_tokens"], 1280)

            # Explicit claude session should not be shadowed by ambient ANTIGRAVITY_CONVERSATION_ID
            via_runtime = collect_runtime_usage(
                "2026-12-11T03:00:00Z",
                "2026-12-11T03:03:00Z",
                claude_session_files=[str(log)],
                environ={"ANTIGRAVITY_CONVERSATION_ID": "33a66b39-12b1-4f6b-9f57-e8f6d043dccb"},
            )
            self.assertTrue(via_runtime["available"], via_runtime)
            self.assertEqual(via_runtime["runtime"], "claude_code")
            self.assertEqual(via_runtime["total_tokens"], 1280)

    def test_metrics_summary_core_signals(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            m = root / "work" / "PRD-20261211-sum" / "metrics.md"
            m.parent.mkdir(parents=True)
            m.write_text(
                "# 需求过程度量：PRD-20261211-sum\n\n"
                "## S3 · 尝试 1\n\n"
                "- 结果：`PASS`\n"
                "- 用时：`120` 秒\n"
                "- Token 来源：`Antigravity transcript usage (1 conversation(s), 4 step(s))`\n"
                "- Token：`input=1000, cached_input=800, output=100, reasoning=0, total=1100`\n\n"
                "## S4 · 尝试 1\n\n"
                "- 结果：`BLOCKED`\n"
                "- 用时：`60` 秒\n"
                "- Token 来源：`NOT_AVAILABLE`\n"
                "- Token：`NOT_AVAILABLE`\n\n"
                "## S4 · 尝试 2\n\n"
                "- 结果：`PASS`\n"
                "- 用时：`90` 秒\n"
                "- Token 来源：`Claude Code session usage (1 session(s), 2 event(s))`\n"
                "- Token：`input=500, cached_input=300, output=50, reasoning=0, total=550`\n\n"
                "## 返工事件 RW-001\n\n"
                "- 类型：`scope_change`\n"
                "- 回路：`NONE`\n"
                "- 项目：`demo`\n"
                "- 来源阶段：`S4`\n"
                "- 目标阶段：`S3`\n"
                "- 事件时间：`2026-12-11T11:00:00+08:00`\n"
                "- 原因：需求新增字段\n"
                "- 关联验收：AC-1\n"
                "- 证据：verify.md\n",
                encoding="utf-8",
            )
            # Also add a fast-track task to confirm separation
            start_fast_track("FT-20261211-check", root, "readonly", "核对日志")

            summary = summarize_metrics(root)
            self.assertTrue(summary["ok"])
            self.assertEqual(summary["standard_tasks"], 1)
            self.assertEqual(summary["fast_track_tasks"], 1)
            self.assertEqual(summary["elapsed_seconds"], 270)
            self.assertEqual(summary["s4_block_rate"]["attempts"], 2)
            self.assertEqual(summary["s4_block_rate"]["blocked"], 1)
            self.assertEqual(summary["s4_block_rate"]["rate"], 0.5)
            self.assertEqual(summary["rework"]["total_events"], 1)
            self.assertEqual(summary["rework"]["by_type"]["scope_change"], 1)
            self.assertEqual(summary["rework"]["scope_change_ratio"], 1.0)
            self.assertEqual(summary["tokens"]["exact_total_tokens"], 1650)
            self.assertEqual(summary["tokens"]["by_runtime"]["antigravity"]["total_tokens"], 1100)
            self.assertEqual(summary["tokens"]["by_runtime"]["claude_code"]["total_tokens"], 550)
            self.assertEqual(summary["tokens"]["missing_attempts"], 1)

    def test_sync_merged_dry_run_apply_and_safe_worktree_cleanup(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            repo, _origin, base_sha = _init_repo_with_origin(root, "api-repo")
            _register_project(root, "api-repo", "projects/api-repo", "origin/master")

            # Task 1: merged via fast-forward + clean workflow worktree
            tid1 = "PRD-20261211-merged-clean"
            wt1 = root / "projects" / "api-repo-worktrees" / tid1
            wt1.parent.mkdir(parents=True, exist_ok=True)
            _git(repo, "worktree", "add", "-b", "feature/" + tid1, str(wt1), "origin/master")
            (wt1 / "app.txt").write_text("base\nfeat1\n", encoding="utf-8")
            _git(wt1, "add", "app.txt")
            _git(wt1, "commit", "-m", "feat1")
            sha1 = _git(wt1, "rev-parse", "HEAD")
            _git(repo, "merge", "--ff-only", sha1)
            _git(repo, "push", "origin", "master")

            st1 = root / "work" / tid1 / "state.md"
            st1.parent.mkdir(parents=True)
            st1.write_text(
                "# {tid} 状态\n\n"
                "- 环节: S5\n"
                "- 状态: 待合并\n"
                "- 闸口A: 跳过\n"
                "- 闸口B: 已批准\n\n"
                "## 目标项目\n\n"
                "| 项目 | 阶段 | 行状态 | 工作目录 | 分支 | 基线 SHA | 实现提交 |\n"
                "|---|---|---|---|---|---|---|\n"
                "| api-repo | S5 | 待合并 | {wt} | feature/{tid} | {base} | {sha} |\n\n"
                "## 资源当前清单\n\n"
                "| resource_id | 项目 | 精确路径或分支 | 归属证据 | 可再生文件及生成证据 | 清理授权 | 当前状态 | 最后核验时间 |\n"
                "|---|---|---|---|---|---|---|---|\n"
                "| wt-1 | api-repo | {wt} | 本工作流创建 | - | S6 非强制移除 | ACTIVE | 2026-12-11T11:00:00+08:00 |\n".format(
                    tid=tid1, wt=str(wt1).replace("\\", "/"), base=base_sha, sha=sha1
                ),
                encoding="utf-8",
            )

            # Task 2: merged via cherry-pick + DIRTY worktree (must NOT be removed!)
            tid2 = "PRD-20261211-merged-dirty"
            wt2 = root / "projects" / "api-repo-worktrees" / tid2
            _git(repo, "worktree", "add", "-b", "feature/" + tid2, str(wt2), "origin/master")
            (wt2 / "extra.txt").write_text("feat2\n", encoding="utf-8")
            _git(wt2, "add", "extra.txt")
            _git(wt2, "commit", "-m", "feat2")
            sha2 = _git(wt2, "rev-parse", "HEAD")
            _git(repo, "cherry-pick", sha2)
            _git(repo, "push", "origin", "master")
            # Leave untracked file in wt2
            (wt2 / "local-scratch.tmp").write_text("keep me", encoding="utf-8")

            st2 = root / "work" / tid2 / "state.md"
            st2.parent.mkdir(parents=True)
            st2.write_text(
                "# {tid} 状态\n\n"
                "- 环节: S5\n"
                "- 状态: 待合并\n\n"
                "## 目标项目\n\n"
                "| 项目 | 阶段 | 行状态 | 工作目录 | 分支 | 基线 SHA | 实现提交 |\n"
                "|---|---|---|---|---|---|---|\n"
                "| api-repo | S5 | 待合并 | {wt} | feature/{tid} | {base} | {sha} |\n".format(
                    tid=tid2, wt=str(wt2).replace("\\", "/"), base=sha1, sha=sha2
                ),
                encoding="utf-8",
            )

            # 1. Dry-run leaves everything untouched
            dry = sync_merged(root, apply=False)
            self.assertEqual(dry["summary"]["ready_to_archive"], 2)
            self.assertTrue(wt1.exists())
            self.assertTrue(wt2.exists())
            self.assertEqual(read_lifecycle(st1.read_text(encoding="utf-8"))["state"], "ACTIVE")

            # 2. Apply + clean-worktrees archives both, removes clean wt1, preserves dirty wt2
            applied = sync_merged(root, apply=True, clean_worktrees=True)
            self.assertEqual(applied["summary"]["archived"], 2)
            self.assertEqual(applied["summary"]["worktrees_cleaned"], 1)
            self.assertEqual(applied["summary"]["worktrees_kept"], 1)
            self.assertFalse(wt1.exists())
            self.assertTrue(wt2.exists())
            self.assertTrue((wt2 / "local-scratch.tmp").exists())

            lc1 = read_lifecycle(st1.read_text(encoding="utf-8"))
            self.assertEqual(lc1["state"], "ARCHIVED")
            self.assertEqual(lc1["closure_reason"], "MERGED")
            self.assertEqual(lc1["cleanup"], "COMPLETE")
            self.assertEqual(lc1["issues"], [])
            self.assertIn("| CLEANED |", st1.read_text(encoding="utf-8"))

            lc2 = read_lifecycle(st2.read_text(encoding="utf-8"))
            self.assertEqual(lc2["state"], "ARCHIVED")
            self.assertEqual(lc2["cleanup"], "PENDING")
            self.assertEqual(lc2["issues"], [])

    def test_fast_track_lifecycle_guardrails_and_escalation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "workflow" / "references").mkdir(parents=True)
            (root / "workflow" / "references" / "fast-track.md").write_text("# Fast-Track\n", encoding="utf-8")
            (root / "prds").mkdir(parents=True)

            # Start hotfix fast-track
            started = start_fast_track("FT-20261211-nil-fix", root, "hotfix", "修复空指针判空", project="example-api")
            self.assertEqual(started["status"], "STARTED")

            # context recognizes fast-track mode cleanly
            ctx = context("FT-20261211-nil-fix", root)
            self.assertEqual(ctx.get("mode"), "fast-track")
            self.assertTrue(ctx["runnable"])
            self.assertIn("work/FT-20261211-nil-fix/fast-track.md", ctx["required"])

            # Guardrail: hotfix > 10 changed lines refuses PASS close
            with self.assertRaises(ValueError) as err:
                close_fast_track(
                    "FT-20261211-nil-fix",
                    root,
                    outcome="PASS",
                    verification="go test ./... PASS",
                    summary="改动 15 行",
                    changed_lines=15,
                    auto_tokens=False,
                )
            self.assertIn("escalate", str(err.exception))

            # Escalate promotes cleanly to S1 with PRD and state.md
            esc = escalate_fast_track("FT-20261211-nil-fix", root, reason="改动超过 10 行且涉及跨仓")
            self.assertEqual(esc["status"], "ESCALATED_TO_S1")
            self.assertTrue((root / "prds" / "FT-20261211-nil-fix.md").is_file())
            self.assertTrue((root / "work" / "FT-20261211-nil-fix" / "state.md").is_file())

            # After escalation, context routes to standard S1
            (root / "workflow" / "stages" / "S1").mkdir(parents=True)
            (root / "workflow" / "stages" / "S1" / "SKILL.md").write_text("# S1\n", encoding="utf-8")
            (root / "workflow" / "references" / "metrics.md").write_text("# metrics\n", encoding="utf-8")
            (root / "config" / "projects").mkdir(parents=True)
            (root / "config" / "projects" / "index.json").write_text('{"schema_version":1,"projects":[]}', encoding="utf-8")
            ctx2 = context("FT-20261211-nil-fix", root)
            self.assertEqual(ctx2["stage"], "S1")
            self.assertNotEqual(ctx2.get("mode"), "fast-track")

            # Valid readonly close
            start_fast_track("FT-20261211-ro", root, "readonly", "核对报表消耗")
            closed = close_fast_track(
                "FT-20261211-ro",
                root,
                outcome="PASS",
                verification="SQL 只读查询 3 条，结果与媒体一致",
                summary="确认数据一致，无代码改动",
                changed_lines=0,
                auto_tokens=False,
            )
            self.assertEqual(closed["status"], "CLOSED")
            self.assertEqual(closed["outcome"], "PASS")


if __name__ == "__main__":
    unittest.main()
