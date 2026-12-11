"""Scan unarchived tasks for commits already merged into delivery targets,
optionally archive state.md and safely remove clean workflow-owned worktrees.
"""

import json
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    from .core import MANIFEST, validate_task_id
    from .lifecycle import read_lifecycle
except ImportError:
    from core import MANIFEST, validate_task_id
    from lifecycle import read_lifecycle


TZ_CN = timezone(timedelta(hours=8))
SHA_RE = re.compile(r"\b[0-9a-f]{7,40}\b", re.IGNORECASE)


def _now_iso() -> str:
    return datetime.now(TZ_CN).replace(microsecond=0).isoformat()


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(path)


def _unquote(value: Any) -> str:
    text = str(value or "").strip()
    quoted = re.fullmatch(r"(`+)(.*?)\1", text)
    return quoted.group(2).strip() if quoted else text


def _run_git(repo: Path, args: List[str], timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo)] + args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _load_project_configs(root: Path) -> Dict[str, Dict[str, Any]]:
    index_path = root / "config" / "projects" / "index.json"
    if not index_path.is_file():
        return {}
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    configs = {}  # type: Dict[str, Dict[str, Any]]
    for entry in index.get("projects", []):
        if not isinstance(entry, dict) or not entry.get("name") or not entry.get("detail"):
            continue
        detail_path = root / entry["detail"]
        if not detail_path.is_file():
            continue
        try:
            configs[entry["name"]] = json.loads(detail_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
    return configs


def _parse_markdown_tables(content: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Return (project_rows, resource_rows) with their line indices for safe updates."""
    project_rows = []  # type: List[Dict[str, Any]]
    resource_rows = []  # type: List[Dict[str, Any]]
    lines = content.splitlines()
    headers = []  # type: List[str]
    table_kind = None  # type: Optional[str]
    for idx, raw in enumerate(lines):
        stripped = raw.strip()
        if not (stripped.startswith("|") and stripped.endswith("|")):
            headers = []
            table_kind = None
            continue
        cells = [_unquote(cell) for cell in stripped[1:-1].split("|")]
        if not headers:
            if "项目" in cells and "阶段" in cells and ("行状态" in cells or "状态" in cells):
                headers = cells
                table_kind = "projects"
            elif "resource_id" in cells and "精确路径或分支" in cells:
                headers = cells
                table_kind = "resources"
            continue
        if all(set(cell) <= set("-: ") for cell in cells):
            continue
        if len(cells) == len(headers):
            row = dict(zip(headers, cells))
            row["_line_index"] = idx
            if table_kind == "projects":
                project_rows.append(row)
            elif table_kind == "resources":
                resource_rows.append(row)
    return project_rows, resource_rows


def _resolve_main_repo(root: Path, project_cfg: Optional[Dict[str, Any]], workdir: str) -> Optional[Path]:
    candidates = []  # type: List[Path]
    if project_cfg and project_cfg.get("path"):
        raw = Path(str(project_cfg["path"]))
        candidates.append(raw if raw.is_absolute() else (root / raw))
    if workdir and workdir not in ("-", "无", "N/A"):
        wd = Path(workdir)
        if not wd.is_absolute():
            wd = root / wd
        if wd.exists():
            res = _run_git(wd, ["rev-parse", "--git-common-dir"])
            if res.returncode == 0 and res.stdout.strip():
                common = Path(res.stdout.strip())
                if not common.is_absolute():
                    common = (wd / common).resolve()
                if common.name == ".git":
                    candidates.append(common.parent)
        # Also infer <repo> from <repo>-worktrees/<id>
        if wd.parent.name.endswith("-worktrees"):
            inferred = wd.parent.parent / wd.parent.name[: -len("-worktrees")]
            candidates.append(inferred)
    for cand in candidates:
        try:
            resolved = cand.expanduser().resolve()
        except OSError:
            continue
        if resolved.is_dir() and (resolved / ".git").exists():
            return resolved
    return None


def _list_worktrees(main_repo: Path) -> Dict[str, Dict[str, str]]:
    """Return normcase(path) -> {path, head, branch} from `git worktree list --porcelain`."""
    res = _run_git(main_repo, ["worktree", "list", "--porcelain"])
    if res.returncode != 0:
        return {}
    entries = {}  # type: Dict[str, Dict[str, str]]
    current = {}  # type: Dict[str, str]
    for line in res.stdout.splitlines() + [""]:
        if not line.strip():
            if current.get("path"):
                key = os.path.normcase(str(Path(current["path"]).resolve()))
                entries[key] = current
            current = {}
            continue
        if line.startswith("worktree "):
            current["path"] = line[len("worktree "):].strip()
        elif line.startswith("HEAD "):
            current["head"] = line[len("HEAD "):].strip()
        elif line.startswith("branch "):
            current["branch"] = line[len("branch "):].strip()
    return entries


def _resolve_ref(repo: Path, ref: str) -> Optional[str]:
    if not ref or ref in ("-", "无", "N/A", "待创建"):
        return None
    res = _run_git(repo, ["rev-parse", "--verify", "--quiet", ref + "^{commit}"])
    if res.returncode == 0 and res.stdout.strip():
        return res.stdout.strip()
    return None


def _candidate_commits(repo: Path, row: Dict[str, Any]) -> List[Tuple[str, str]]:
    """Return ordered [(label, full_sha)] candidates from 实现提交 and 分支."""
    candidates = []  # type: List[Tuple[str, str]]
    seen = set()
    commit_cell = str(row.get("实现提交") or "").strip()
    for token in SHA_RE.findall(commit_cell):
        sha = _resolve_ref(repo, token)
        if sha and sha not in seen:
            seen.add(sha)
            candidates.append(("commit:" + token, sha))
    branch_cell = str(row.get("分支") or "").strip()
    if branch_cell and branch_cell not in ("-", "无", "N/A", "待创建"):
        # Handle annotated cells like "feature/xxx（说明）"
        branch_name = re.split(r"[\s（(，,；;]", branch_cell, maxsplit=1)[0].strip("`")
        if branch_name:
            for ref in (branch_name, "origin/" + branch_name):
                sha = _resolve_ref(repo, ref)
                if sha and sha not in seen:
                    seen.add(sha)
                    candidates.append(("branch:" + ref, sha))
    return candidates


def _check_merged_into_target(
    repo: Path,
    target_ref: str,
    base_sha: Optional[str],
    candidates: List[Tuple[str, str]],
) -> Dict[str, Any]:
    target_sha = _resolve_ref(repo, target_ref)
    if not target_sha:
        return {"merged": False, "reason": "delivery target ref not found: " + target_ref, "target_ref": target_ref}
    if not candidates:
        return {"merged": False, "reason": "no resolvable commit or branch found in repo", "target_ref": target_ref, "target_sha": target_sha}

    for label, sha in candidates:
        if base_sha and sha == base_sha:
            continue
        anc = _run_git(repo, ["merge-base", "--is-ancestor", sha, target_sha])
        if anc.returncode == 0:
            return {
                "merged": True,
                "method": "MERGE_ANCESTOR",
                "candidate": label,
                "commit_sha": sha,
                "target_ref": target_ref,
                "target_sha": target_sha,
            }
        # Patch-id equivalence check (handles cherry-pick / rebase merges accurately)
        cherry = _run_git(repo, ["cherry", target_sha, sha])
        if cherry.returncode == 0:
            lines = [ln.strip() for ln in cherry.stdout.splitlines() if ln.strip()]
            if lines and all(ln.startswith("- ") for ln in lines):
                return {
                    "merged": True,
                    "method": "PATCH_EQUIVALENT",
                    "candidate": label,
                    "commit_sha": sha,
                    "target_ref": target_ref,
                    "target_sha": target_sha,
                }
    return {
        "merged": False,
        "reason": "commit/branch is not merged into " + target_ref,
        "target_ref": target_ref,
        "target_sha": target_sha,
        "checked_candidates": [c[0] for c in candidates],
    }


def _inspect_worktree(
    main_repo: Path,
    wt_path_str: str,
    task_id: str,
    resource_rows: List[Dict[str, Any]],
    registered_worktrees: Dict[str, Dict[str, str]],
) -> Optional[Dict[str, Any]]:
    if not wt_path_str or wt_path_str in ("-", "无", "N/A"):
        return None
    wt_path = Path(wt_path_str).expanduser()
    if not wt_path.is_absolute():
        return None
    if not wt_path.exists():
        return {"path": str(wt_path), "exists": False, "removable": False, "reason": "already absent"}
    resolved_wt = wt_path.resolve()
    norm_wt = os.path.normcase(str(resolved_wt))
    norm_main = os.path.normcase(str(main_repo.resolve()))
    if norm_wt == norm_main:
        return {"path": str(resolved_wt), "exists": True, "removable": False, "reason": "is main repository, not a temporary worktree"}
    if norm_wt not in registered_worktrees:
        return {"path": str(resolved_wt), "exists": True, "removable": False, "reason": "not listed in git worktree list --porcelain"}

    # Verify workflow ownership (convention path OR explicit resource table evidence)
    convention_owned = resolved_wt.name == task_id and resolved_wt.parent.name.endswith("-worktrees")
    explicit_owned = False
    for rrow in resource_rows:
        rpath = str(rrow.get("精确路径或分支") or "").strip()
        if rpath and os.path.normcase(str(Path(rpath).expanduser().resolve(strict=False))) == norm_wt:
            owner = str(rrow.get("归属证据") or "")
            if "本工作流创建" in owner:
                explicit_owned = True
                break
    if not (convention_owned or explicit_owned):
        return {"path": str(resolved_wt), "exists": True, "removable": False, "reason": "ownership not verified as workflow-created worktree"}

    # Strict cleanliness check per workflow/references/worktrees.md
    st = _run_git(resolved_wt, ["status", "--porcelain", "--ignored"])
    if st.returncode != 0:
        return {"path": str(resolved_wt), "exists": True, "removable": False, "reason": "git status --porcelain --ignored failed"}
    if st.stdout.strip():
        dirty_count = len([ln for ln in st.stdout.splitlines() if ln.strip()])
        return {
            "path": str(resolved_wt),
            "exists": True,
            "removable": False,
            "reason": "worktree is not clean ({} tracked/untracked/ignored item(s))".format(dirty_count),
        }
    return {
        "path": str(resolved_wt),
        "main_repo": str(main_repo.resolve()),
        "exists": True,
        "removable": True,
        "reason": "clean workflow-owned worktree",
    }


def _update_top_bullet(content: str, label: str, value: str, insert_after: Optional[str] = None) -> str:
    top, sep, rest = content.partition("\n## ")
    pattern = re.compile(r"^(-\s+" + re.escape(label) + r"[：:]\s*).*$", re.MULTILINE)
    if pattern.search(top):
        new_top = pattern.sub(lambda m: "- {}: {}".format(label, value), top, count=1)
    else:
        lines = top.splitlines()
        inserted = False
        if insert_after:
            out = []
            for ln in lines:
                out.append(ln)
                if not inserted and re.match(r"^-\s+" + re.escape(insert_after) + r"[：:]", ln):
                    out.append("- {}: {}".format(label, value))
                    inserted = True
            lines = out
        if not inserted:
            lines.append("- {}: {}".format(label, value))
        new_top = "\n".join(lines)
    return new_top + (sep + rest if sep else "")


def _rewrite_table_cells(content: str, updates_by_line: Dict[int, Dict[str, str]]) -> str:
    if not updates_by_line:
        return content
    lines = content.splitlines()
    # Re-locate headers for each targeted line
    headers_for_line = {}  # type: Dict[int, List[str]]
    current_headers = []  # type: List[str]
    for idx, raw in enumerate(lines):
        stripped = raw.strip()
        if not (stripped.startswith("|") and stripped.endswith("|")):
            current_headers = []
            continue
        cells = [_unquote(cell) for cell in stripped[1:-1].split("|")]
        if not current_headers:
            current_headers = cells
            continue
        if all(set(cell) <= set("-: ") for cell in cells):
            continue
        if idx in updates_by_line and len(cells) == len(current_headers):
            headers_for_line[idx] = current_headers
    for idx, replacements in updates_by_line.items():
        hdrs = headers_for_line.get(idx)
        if not hdrs:
            continue
        raw_cells = [c.strip() for c in lines[idx].strip()[1:-1].split("|")]
        for col_name, new_val in replacements.items():
            if col_name in hdrs:
                raw_cells[hdrs.index(col_name)] = new_val
        lines[idx] = "| " + " | ".join(raw_cells) + " |"
    return "\n".join(lines) + ("\n" if content.endswith("\n") else "")


def _upsert_summary_section(content: str, summary_fields: Dict[str, str]) -> str:
    block = (
        "## 当前状态摘要\n\n"
        "- 生命周期: {state}\n"
        "- 关闭原因: {closure_reason}\n"
        "- 交付形态: {delivery_form}\n"
        "- 人工验收: {acceptance}\n"
        "- 合入: {merge}\n"
        "- 部署: {deployment}\n"
        "- 清理: {cleanup}\n"
        "- 状态依据: {evidence}\n"
        "- 检查时间: {checked_at}\n"
    ).format(**summary_fields)
    sections = list(re.finditer(r"(?m)^## 当前状态摘要\s*$", content))
    if len(sections) == 1:
        start = sections[0].start()
        tail = content[sections[0].end():]
        next_sec = re.search(r"(?m)^## ", tail)
        end = sections[0].end() + next_sec.start() if next_sec else len(content)
        prefix = content[:start].rstrip()
        suffix = content[end:].lstrip("\n")
        if suffix:
            return prefix + "\n\n" + block + "\n" + suffix
        return prefix + "\n\n" + block
    return content.rstrip() + "\n\n" + block


def sync_merged(
    root: Path,
    task_ids: Optional[List[str]] = None,
    apply: bool = False,
    clean_worktrees: bool = False,
    fetch: bool = False,
) -> Dict[str, Any]:
    if clean_worktrees and not apply:
        raise ValueError("--clean-worktrees requires --apply")
    project_configs = _load_project_configs(root)
    work_dir = root / "work"
    if task_ids:
        selected_ids = []
        for tid in task_ids:
            valid, reason = validate_task_id(tid)
            if not valid:
                raise ValueError(reason)
            selected_ids.append(tid)
    else:
        selected_ids = sorted(
            entry.name for entry in work_dir.iterdir()
            if entry.is_dir() and (entry / "state.md").is_file()
        ) if work_dir.is_dir() else []

    fetched_repos = set()
    worktree_cache = {}  # type: Dict[str, Dict[str, Dict[str, str]]]
    results = []  # type: List[Dict[str, Any]]
    counts = {
        "scanned": 0,
        "already_closed": 0,
        "ready_to_archive": 0,
        "archived": 0,
        "partial_merged": 0,
        "not_merged": 0,
        "skipped": 0,
        "worktrees_cleaned": 0,
        "worktrees_kept": 0,
    }

    for tid in selected_ids:
        state_path = work_dir / tid / "state.md"
        if not state_path.is_file():
            counts["skipped"] += 1
            results.append({"task_id": tid, "status": "SKIPPED", "reason": "state.md not found"})
            continue
        counts["scanned"] += 1
        content = state_path.read_text(encoding="utf-8", errors="replace")
        lc = read_lifecycle(content)
        if lc["state"] in ("ARCHIVED", "CANCELLED"):
            counts["already_closed"] += 1
            if task_ids:
                results.append({"task_id": tid, "status": "ALREADY_CLOSED", "lifecycle": lc["state"]})
            continue

        project_rows, resource_rows = _parse_markdown_tables(content)
        if not project_rows:
            counts["skipped"] += 1
            results.append({"task_id": tid, "status": "SKIPPED", "reason": "no project rows in state.md"})
            continue

        project_checks = []
        merged_count = 0
        code_project_count = 0
        worktree_reports = []
        for row in project_rows:
            pname = str(row.get("项目") or "").strip()
            cfg = project_configs.get(pname)
            workdir = str(row.get("工作目录") or "").strip()
            branch_val = str(row.get("分支") or "").strip()
            commit_val = str(row.get("实现提交") or "").strip()
            row_status = str(row.get("行状态") or row.get("状态") or "").strip()

            # Skip explicitly readonly dependency rows that have no branch/commit
            if (not branch_val or branch_val in ("-", "无", "N/A")) and (not commit_val or commit_val in ("-", "无", "N/A")):
                if "只读" in row_status or "只读" in str(row.get("说明") or ""):
                    project_checks.append({"project": pname, "readonly": True, "merged": True, "reason": "readonly project"})
                    continue

            code_project_count += 1
            main_repo = _resolve_main_repo(root, cfg, workdir)
            if not main_repo:
                project_checks.append({"project": pname, "merged": False, "reason": "git repository not found"})
                continue

            repo_key = os.path.normcase(str(main_repo))
            if fetch and repo_key not in fetched_repos:
                _run_git(main_repo, ["fetch", "origin", "--prune"], timeout=60)
                fetched_repos.add(repo_key)
            if repo_key not in worktree_cache:
                worktree_cache[repo_key] = _list_worktrees(main_repo)

            target_ref = ((cfg or {}).get("branch_model") or {}).get("base") or "origin/master"
            base_sha = _resolve_ref(main_repo, str(row.get("基线 SHA") or "").strip())
            candidates = _candidate_commits(main_repo, row)
            check = _check_merged_into_target(main_repo, target_ref, base_sha, candidates)
            check["project"] = pname
            check["_line_index"] = row["_line_index"]
            check["_has_legacy_status_col"] = "行状态" not in row and "状态" in row
            project_checks.append(check)
            if check.get("merged"):
                merged_count += 1

            wt = _inspect_worktree(main_repo, workdir, tid, resource_rows, worktree_cache[repo_key])
            if wt is not None:
                wt["project"] = pname
                worktree_reports.append(wt)

        if code_project_count == 0:
            counts["skipped"] += 1
            results.append({"task_id": tid, "status": "SKIPPED", "reason": "no code-delivery project rows", "projects": project_checks})
            continue

        if merged_count == code_project_count:
            counts["ready_to_archive"] += 1
            task_result = {
                "task_id": tid,
                "status": "READY_TO_ARCHIVE",
                "projects": [
                    {k: v for k, v in p.items() if not k.startswith("_")} for p in project_checks
                ],
                "worktrees": worktree_reports,
            }
            if apply:
                now = _now_iso()
                cleaned_paths = set()
                remaining_worktrees = False
                for wt in worktree_reports:
                    if not wt.get("exists"):
                        continue
                    if clean_worktrees and wt.get("removable"):
                        rm = _run_git(Path(wt["main_repo"]), ["worktree", "remove", wt["path"]])
                        if rm.returncode == 0:
                            wt["action"] = "CLEANED"
                            cleaned_paths.add(os.path.normcase(wt["path"]))
                            counts["worktrees_cleaned"] += 1
                        else:
                            wt["action"] = "CLEAN_FAILED"
                            wt["error"] = (rm.stderr or rm.stdout).strip()
                            remaining_worktrees = True
                            counts["worktrees_kept"] += 1
                    else:
                        wt["action"] = "KEPT"
                        remaining_worktrees = True
                        counts["worktrees_kept"] += 1

                # Prepare atomic updates to state.md
                updated = _update_top_bullet(content, "环节", "S6")
                updated = _update_top_bullet(updated, "状态", "DONE（sync-merged 自动归档）", insert_after="环节")
                updated = _update_top_bullet(updated, "更新时间", now, insert_after="状态")

                table_updates = {}  # type: Dict[int, Dict[str, str]]
                for p in project_checks:
                    if "_line_index" in p:
                        status_col = "状态" if p.get("_has_legacy_status_col") else "行状态"
                        table_updates[p["_line_index"]] = {"阶段": "S6", status_col: "DONE"}
                for rrow in resource_rows:
                    rpath = str(rrow.get("精确路径或分支") or "").strip()
                    if rpath:
                        norm_r = os.path.normcase(str(Path(rpath).expanduser().resolve(strict=False)))
                        if norm_r in cleaned_paths:
                            table_updates[rrow["_line_index"]] = {"当前状态": "CLEANED", "最后核验时间": now}
                updated = _rewrite_table_cells(updated, table_updates)

                evidence_parts = []
                for p in project_checks:
                    if p.get("readonly"):
                        continue
                    evidence_parts.append(
                        "{} 已通过 {} 验证合入 {}（{}，提交 {}）".format(
                            p["project"],
                            p.get("method"),
                            p.get("target_ref"),
                            (p.get("target_sha") or "")[:10],
                            (p.get("commit_sha") or "")[:10],
                        )
                    )
                delivery_form = lc["delivery_form"] if lc["delivery_form"] not in ("UNKNOWN", "NONE") else "BRANCH"
                cleanup_state = "PENDING" if remaining_worktrees else "COMPLETE"
                updated = _upsert_summary_section(
                    updated,
                    {
                        "state": "ARCHIVED",
                        "closure_reason": "MERGED",
                        "delivery_form": delivery_form,
                        "acceptance": "PASS",
                        "merge": "MERGED",
                        "deployment": lc["deployment"] if lc["deployment"] in MANIFEST["lifecycle"]["deployment"] else "UNKNOWN",
                        "cleanup": cleanup_state,
                        "evidence": "sync-merged 自动核验：" + "；".join(evidence_parts),
                        "checked_at": now,
                    },
                )
                verify_lc = read_lifecycle(updated)
                if verify_lc["state"] != "ARCHIVED" or verify_lc["issues"]:
                    raise ValueError("generated archived state.md failed lifecycle validation: " + "; ".join(verify_lc["issues"]))
                _atomic_write_text(state_path, updated)
                counts["archived"] += 1
                task_result["status"] = "ARCHIVED"
                task_result["cleanup"] = cleanup_state
            results.append(task_result)
        elif merged_count > 0:
            counts["partial_merged"] += 1
            results.append({
                "task_id": tid,
                "status": "PARTIAL_MERGED",
                "projects": [{k: v for k, v in p.items() if not k.startswith("_")} for p in project_checks],
                "worktrees": worktree_reports,
            })
        else:
            counts["not_merged"] += 1
            if task_ids:
                results.append({
                    "task_id": tid,
                    "status": "NOT_MERGED",
                    "projects": [{k: v for k, v in p.items() if not k.startswith("_")} for p in project_checks],
                })

    return {
        "ok": True,
        "mode": "apply" if apply else "dry_run",
        "clean_worktrees": clean_worktrees,
        "fetch": fetch,
        "summary": counts,
        "tasks": results,
    }
